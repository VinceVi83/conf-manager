"""Shared pytest glue: colored progress bar and per-test results recap for project conftests."""

import os
import sys

import pytest

try:
    from .progress_bar import ProgressBar
except ImportError:
    from progress_bar import ProgressBar


def conftest_hooks(bar_env="PROGRESS_BAR", recap=True, tb_short=True):
    bar = None
    results = []
    file_options = {}
    last_file = None
    verbose = False

    def pytest_configure(config):
        nonlocal verbose
        args = config.invocation_params.args
        if tb_short and not any(arg == "--tb" or str(arg).startswith("--tb=") for arg in args):
            config.option.tbstyle = "short"
        verbose = config.getoption("verbose", 0) > 0

    def _skip_reason(report) -> str:
        longrepr = getattr(report, "longrepr", None)
        if isinstance(longrepr, tuple) and longrepr:
            text = str(longrepr[-1])
        else:
            text = str(longrepr or "")
        return text.removeprefix("Skipped: ").strip()

    def _record_cell(outcome: str) -> None:
        if bar is None:
            return
        end = "\n" if verbose or len(bar.cells) + 1 >= bar.total else ""
        bar.record(outcome, end=end)

    @pytest.hookimpl(trylast=True)
    def pytest_runtest_logreport(report):
        nonlocal last_file
        if bar is not None:
            path = report.nodeid.split("::", 1)[0]
            if path != last_file:
                last_file = path
                bar.set_options(file_options.get(path))
        if report.outcome == "skipped" and report.when in ("setup", "call"):
            results.append((report.nodeid, "SKIPPED", _skip_reason(report)))
            _record_cell("skip")
        elif report.when == "setup" and report.outcome == "failed":
            results.append((report.nodeid, "ERROR", ""))
            _record_cell("fail")
        elif report.when == "call":
            results.append((report.nodeid, report.outcome.upper(), ""))
            _record_cell("ok" if report.outcome == "passed" else "fail")
        elif report.when == "teardown" and report.outcome == "failed":
            results.append((report.nodeid, "FAILED", ""))
            _record_cell("fail")

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(session, config, items):
        nonlocal bar, last_file
        file_options.clear()
        env = os.environ.get(bar_env)
        out = sys.__stdout__ or sys.stdout
        on = env == "1" or (env != "0" and bool(out.isatty()))
        if not on or not items or config.getoption("collectonly", False):
            bar = None
            last_file = None
            return
        bar = ProgressBar(len(items), out=out, on=on)
        bar.color = on and config.getoption("color", None) != "no"
        for item in items:
            module = getattr(item, "module", None)
            options = getattr(module, "BAR_OPTIONS", None) if module is not None else None
            if options:
                file_options[item.nodeid.split("::", 1)[0]] = dict(options)
        last_file = None
        bar.redraw()

    def pytest_terminal_summary(terminalreporter):
        if not recap or not results:
            return
        width = max(len(status) for _, status, _ in results)
        terminalreporter.write_line("")
        terminalreporter.write_line("--- Per-test results ---")
        for nodeid, status, reason in results:
            line = f"{status:<{width}}  {nodeid.split('::', 1)[-1]}"
            if reason:
                line += f"  ({reason})"
            terminalreporter.write_line(line)

    return {
        "pytest_configure": pytest_configure,
        "pytest_runtest_logreport": pytest_runtest_logreport,
        "pytest_collection_modifyitems": pytest_collection_modifyitems,
        "pytest_terminal_summary": pytest_terminal_summary,
    }