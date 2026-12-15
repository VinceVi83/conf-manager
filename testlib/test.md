# testlib/ — shared colored progress bar + pytest glue

Stdlib-only engine + pytest glue shared across projects (Python 3.8+ for the bar, pytest for the glue). Reference hosts: the fakellm suite (`tests/conftest.py` for pytest, `tests/selftest.py` standalone, `common/tests/test_all.py` master runner — a `FractionBar` subclass streaming child progress into the bar).

## Files

| File | Role |
|---|---|
| `progress_bar.py` | engine: `BarOptions` + `ProgressBar` |
| `pytest_helpers.py` | pytest glue: `conftest_hooks()` (bar + recap + short tb) |
| `progress_bar_example.py` | runnable demo (8 steps, one deliberate failure) |

## pytest (thin conftest)

```python
from common.testlib.pytest_helpers import conftest_hooks

globals().update(conftest_hooks(bar_env="FAKELLM_BAR"))
```

| Parameter | Default | Effect |
|---|---|---|
| `bar_env` | `"PROGRESS_BAR"` | env var forcing the bar on/off (`1`/`0`); TTY auto-detection otherwise |
| `recap` | `True` | per-test results recap in the terminal summary (skip reasons included) |
| `tb_short` | `True` | `--tb=short` unless given on the command line |

Any test module may define a module-level `BAR_OPTIONS` dict; the hooks pick it up per file. Requires pytest and a repo root importable as a package (`tests/` with `__init__.py`).

## Standalone script

```python
from common.testlib.progress_bar import ProgressBar

bar = ProgressBar(len(items), options={"title": "mysuite", "cell_width": 3})
bar.start()
for i, name in enumerate(items):
    bar.begin(i, name)                  # yellow cell + spinner
    ok = do_work(name)
    bar.record("ok" if ok else "fail")  # green/red cell
    bar.say(f"[{i + 1}/{len(items)}] {'PASS' if ok else 'FAIL'}  {name}")
bar.stop()
bar.redraw(end="\n")
```

The fakellm master runner (`common/tests/test_all.py`) subclasses `ProgressBar` as `FractionBar`: the current cell fills fractionally from the child's own progress and turns red on failure.

## API

Constructor: `ProgressBar(total, options=None, out=None, on=None, env="PROGRESS_BAR")` — `on=None` auto-detects (TTY or env var), `options` overrides any `BarOptions.DEFAULTS` key.

| Method | Effect |
|---|---|
| `start()` / `stop()` | draw the bar + spawn the spinner thread / stop it |
| `begin(i, name="")` | item running: yellow cell + spinner |
| `record("ok"/"fail"/"skip", end="")` | append the finished item's cell |
| `say(line)` | detail line replacing the bar frame |
| `set_options(mapping)` | personalise on the fly (per file) |
| `redraw(end="")` | in-place redraw |
| `paint(text, color)` | ANSI wrap respecting the on/off state |

## BarOptions.DEFAULTS

| Key | Default | Meaning |
|---|---|---|
| `title` | `""` | text before the bar |
| `cell_width` | `1` | characters per cell; `0` = proportional only |
| `max_cells` / `bar_width` | `48` / `48` | above `max_cells` items the bar becomes proportional |
| `filled` / `pending` / `running` | `█` / `░` / `▓` | cell characters |
| `ok_color` / `fail_color` | `32` / `31` | green passed, red failed |
| `run_color` / `skip_color` | `33` / `33` | yellow running, yellow skipped |
| `show_counter` / `show_percent` | `True` | `n/total` and `(p%)` |
| `spinner` | braille set | `""` disables the animation thread |
| `tick` | `0.15` | spinner refresh delay (seconds) |

## Demo and detection

```bash
python common/testlib/progress_bar_example.py
PROGRESS_BAR=1 python common/testlib/progress_bar_example.py | cat   # piped
```

Auto on when stdout is a TTY; `<env>=1` forces on (even piped), `<env>=0` forces off. Thread-safe: the spinner runs in a daemon thread and every draw holds a lock. Hosts without color should set `bar.color = False` after construction.