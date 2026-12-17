"""Pytest wiring for the submodule suite: colored progress bar (PROGRESS_BAR), per-test recap, short tracebacks."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from common.testlib.pytest_helpers import conftest_hooks

globals().update(conftest_hooks(bar_env="PROGRESS_BAR"))