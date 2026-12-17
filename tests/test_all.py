"""Master runner: executes every <project>/tests/ part live in isolated subprocesses, streamed through a fractional progress bar."""

import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

_ROOT = Path(__file__).absolute().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from common.testlib.progress_bar import ProgressBar

BAR_OPTIONS = {"title": "all", "cell_width": 8}

CFG_TIMEOUT_SECONDS = 1800
CFG_PREFIX = "  | "

CFG_SELFTST_LINE = re.compile(r"^\[(\d+)/(\d+)\] (PASS|FAIL)")
CFG_PYTEST_PCT = re.compile(r"\[ *(\d+)%\]")
CFG_PYTEST_BAD = re.compile(r"\b(?:FAILED|ERROR)\b")

_BAR = None


def _paint(text: str, color: str) -> str:
    return _BAR.paint(text, color) if _BAR is not None else text


def _say(line: str) -> None:
    if _BAR is not None:
        _BAR.say(line)
    else:
        print(line)


def _child_env() -> dict:
    return {**os.environ, "PYTHONUNBUFFERED": "1", "PROGRESS_BAR": "0"}


def _sub_progress_from(line: str):
    match = CFG_SELFTST_LINE.match(line)
    if match:
        return int(match.group(1)) / int(match.group(2)), match.group(3) == "FAIL"
    match = CFG_PYTEST_PCT.search(line)
    if match:
        return int(match.group(1)) / 100, bool(CFG_PYTEST_BAD.search(line))
    return None


class FractionBar(ProgressBar):
    """Bar whose current cell fills fractionally while the part runs; red once the child reports a failure."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fraction = 0.0
        self.failed = False

    def set_fraction(self, value: float, failed: bool = False) -> None:
        with self._lock:
            self.fraction = max(0.0, min(1.0, value))
            if failed:
                self.failed = True

    def reset(self) -> None:
        with self._lock:
            self.fraction = 0.0
            self.failed = False

    def _render(self):
        o = self.opts
        done = min(len(self.cells), self.total)
        colors = {"ok": o.ok_color, "fail": o.fail_color, "skip": o.skip_color}
        if o.cell_width and self.total <= o.max_cells:
            cells = []
            for i in range(self.total):
                if i < done:
                    cells.append(self._paint(o.filled * o.cell_width,
                                             colors.get(self.cells[i], o.fail_color)))
                elif i == self.current:
                    filled = int(round(self.fraction * o.cell_width))
                    color = o.fail_color if self.failed else o.ok_color
                    cells.append(self._paint(o.filled * filled, color)
                                 + self._paint(o.running * (o.cell_width - filled),
                                               o.run_color))
                else:
                    cells.append(o.pending * o.cell_width)
            bar = "".join(cells)
        else:
            filled = round(o.bar_width * done / self.total) if self.total else 0
            last = colors.get(self.cells[-1], o.ok_color) if self.cells else o.ok_color
            bar = self._paint(o.filled * filled, last) + o.pending * (o.bar_width - filled)
        text = (o.title + " ") if o.title else ""
        text += f"[{bar}]"
        if o.show_counter:
            text += f" {done}/{self.total}"
        if o.show_percent and self.total:
            pct = 100 * (done + (self.fraction if self.current >= 0 else 0)) / self.total
            text += f" ({round(pct)}%)"
        fails = sum(1 for c in self.cells if c == "fail")
        skips = sum(1 for c in self.cells if c == "skip")
        if fails:
            text += self._paint(f"  {fails} failed", o.fail_color)
        if skips:
            text += self._paint(f"  {skips} skipped", o.skip_color)
        if self.current >= 0 and o.spinner:
            text += f"  {o.spinner[self._spin % len(o.spinner)]}"
            text += f" {self.current_name}..." if self.current_name else "..."
        return text


def _stream(proc: subprocess.Popen, deadline: float) -> bool:
    done = {"flag": False}

    def reader():
        try:
            for line in proc.stdout:
                text = line.rstrip("\n")
                progress = _sub_progress_from(text)
                if progress is not None and _BAR is not None:
                    _BAR.set_fraction(progress[0], failed=progress[1])
                _say(CFG_PREFIX + text)
        finally:
            done["flag"] = True

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    while not done["flag"]:
        if time.monotonic() > deadline and proc.poll() is None:
            proc.kill()
            _say(CFG_PREFIX + f"[timed out after {CFG_TIMEOUT_SECONDS}s]")
            return False
        time.sleep(0.2)
    thread.join(timeout=5)
    return True


def run_part(name: str, command: list, index: int, total: int):
    _BAR.reset()
    _BAR.begin(index, name)
    _say(f">> part {index + 1}/{total}: {name}  ($ {' '.join(command)})")
    proc = subprocess.Popen(
        command, cwd=str(_ROOT), env=_child_env(),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1,
    )
    streamed = _stream(proc, time.monotonic() + CFG_TIMEOUT_SECONDS)
    code = proc.wait()
    ok = streamed and code == 0
    status = _paint("PASS", "32") if ok else _paint("FAIL", "31")
    detail = f"exit={code}" if streamed else "timed out"
    _BAR.record("ok" if ok else "fail")
    _BAR.reset()
    _say(f"[{index + 1}/{total}] {status}  {name:<14} {detail}")
    return ok, name


def discover_parts() -> list:
    tests_dir = _ROOT / "tests"
    parts = []
    for path in sorted(tests_dir.glob("test_*.py")):
        rel = path.relative_to(_ROOT)
        parts.append((path.stem.removeprefix("test_"),
                      [sys.executable, "-m", "pytest", str(rel), "-v", "--color=no"]))
    if (tests_dir / "selftest.py").exists():
        parts.append(("selftest", [sys.executable, "tests/selftest.py"]))
    return parts


def main(argv):
    global _BAR
    parts = discover_parts()
    if argv:
        parts = [part for part in parts if any(arg in part[0] for arg in argv)]
        if not parts:
            known = ", ".join(name for name, _ in discover_parts()) or "(none)"
            print(f"no part matches {argv}; known parts: {known}")
            return 1
    if not parts:
        print(f"no test parts found in {_ROOT / 'tests'}")
        return 1
    total = len(parts)
    _BAR = FractionBar(total, options=BAR_OPTIONS, env="PROGRESS_BAR")
    _BAR.start()
    results = [run_part(name, command, i, total) for i, (name, command) in enumerate(parts)]
    _BAR.stop()
    _BAR.redraw(end="\n")
    failed = [name for ok, name in results if not ok]
    summary = f"{total - len(failed)}/{total} passed"
    if failed:
        summary += " - failed: " + ", ".join(failed)
    print(f"\n{_paint(summary, '32' if not failed else '31')}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))