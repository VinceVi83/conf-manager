# Coding conventions

Guidelines for the agents (and humans) working on this code — in this repo and in every project using the `common/` submodule. Skim-friendly: tables and one-idea lines; details live in the code or in the matching `.md`.

## Python files

| Rule | Detail |
|---|---|
| Module docstring | One line on top: what the file is + key traits (`"""faster-whisper engine: CPU/GPU model loading and transcription."""`). A detail paragraph only when the summary is not enough. |
| Function/method docstrings | None by default — the name and type hints tell the story. Keep one only for MCP tools (project-dependent) or public-API functions where the docstring carries the reading contract (parameters, return shape, side effects). |
| Class docstrings | One line, and only when the class is not obvious. |
| Type hints | On public signatures: `def handle(endpoint: str, body: dict) -> dict:`. |
| Imports | stdlib → third-party → local, alphabetical inside each group. Submodule files fall back: `try: from common.conf_manager import cfg` / `except ImportError: from conf_manager import cfg`. |
| Stdlib-first | Prefer stdlib solutions; dependencies only when needed (the testlib bar is stdlib-only). Python 3.10+ for the project, 3.8+ for testlib. |
| Runnable from anywhere | Scripts and tests insert the project root first: `_ROOT = Path(__file__).resolve().parents[N]` + `sys.path.insert`. |
| Logging | Module-level `logger = logging.getLogger(__name__)`; `conf_manager.setup_logging()` configures the root logger once (console + `debug.log`). Named loggers for dedicated outputs (`"realtime"`, `"router_filter.requests"`). |
| Comments | Explain *why*, not *what*: one line max, above the constant or function, only when the code does not tell the story. No narrative blocks — context lives in the docs (README/INSTALL), not in comments. |

## Configuration (`cfg`)

- Single source of truth for deployment values: `from common.conf_manager import cfg` — importing initialises it and creates/merges the runtime YAML under `~/Documents/`.
- Attribute access `cfg.common.llm_gateway.port`; dotted checks `Utils.is_configured("a.b.c")`; feature gating `Utils.feature_enabled("name")`.
- Only "super globals" shared across scripts live in the YAML; everything else stays hardcoded in the script.
- `cfg` is read-only after load; merging never overwrites existing user values.
- Never hardcode ports, paths or keys in tests/scripts — read them from `cfg`; no environment overrides either (see *Constants*).

## Constants

| Rule | Example |
|---|---|
| UPPER_CASE at module level, no inline magic numbers | `CFG_TIMEOUT_SECONDS = 1800` |
| `CFG_` prefix in tests/runners/config scripts | `CFG_STT_PORT`, `CFG_SAMPLE_PATH`, `CFG_EXTENSIONS` |
| cfg-derived value read once at the top | `CFG_STT_PORT = int(cfg.common.llm_gateway.stt_port)` |
| Bar personalisation as a module dict | `BAR_OPTIONS = {"title": "selftest", "cell_width": 3}` |

**No environment variables — ever**: `os.environ` / `os.getenv` are banned.

- Every tunable value is a named constant in the top block of the script.
- The top block is the review point: per constant, keep it hardcoded or promote it to a `cfg` key (high-level, shareable parameters).
- Sole exception — test plumbing: the bar on/off toggle (`PROGRESS_BAR`) and the master runner's child env (`PROGRESS_BAR=0`, `PYTHONUNBUFFERED=1`).

## Clients and contracts (`common/`)

- Client methods return `{"content": str}` or `{"error": str}`; async variants mirror with an `a` prefix (`acall`, `atranscribe`, `alist`).
- One singleton client: module-level `llm`; `__new__` returns the same instance, `__init__` guarded by `_initialized`.
- Clients are built from `cfg` (server IP/MAC, ports, WOL), not from call-site arguments.

## Services (gateways, proxy)

- OpenAI-compatible error shapes: 400 missing `model` · 401 bad key · 403 filter rejection · 404 unknown engine/model · 503 engine down.
- Per-client filters expose `handle(endpoint, body) -> dict` or raise `RejectRequest`; loaded once at startup.
- Request logs record the configured key values only; other keys are listed by name.

## Tests

| Rule | Detail |
|---|---|
| Layout | `<project>/tests/`: pytest `test_*.py` + `__init__.py` + thin `conftest.py` + standalone scripts (`selftest.py`); shared audio fixture: `common/sample.wav`. |
| conftest | Two lines: `globals().update(conftest_hooks(bar_env="PROGRESS_BAR"))` (submodule conftests insert the root path first). |
| Services running | Tests exercise the real running services; stub the network (`monkeypatch`) only when it is not useful for the case. |
| Web-interface tests | Isolated mock instance: patch `cfg.config_dir` to `<config_dir>/mock/` (never a sibling `-test` dir), seed its JSON data, serve a fixed test port; drive the UI headless — video and failure screenshots under `mock/artifacts/`. |
| Fail, never skip | When the target is missing the test fails with the reason — activate the service, then re-run; `pytest.skip` is banned. Ports/targets from `cfg`; run from the repo root. |
| Parametrise | One test function run once per value — `@pytest.mark.parametrize("engine", ENGINES)` over discovered values — instead of N copy-pasted tests. |
| Standalone selftest | Small `Check` runner per check; one `[i/N] PASS\|FAIL  name  detail` line each; exit 0 only if all pass. |
| Master runner | `common/tests/test_all.py` discovers `<project>/tests/` (selftest last), runs each part as an isolated subprocess under one fractional bar (`PROGRESS_BAR=0` for children), filters by part-name args, prints `N/M passed - failed: ...`. |
| Every runner | Final one-line summary + proper exit code (0 = all passed). |
| Who runs them | Hand the test command to the user for the final check; the agent runs tests itself only when it needs to check or probe. |

## Progress bar (`testlib/`)

- pytest: `conftest_hooks(bar_env=...)` in the conftest + optional module-level `BAR_OPTIONS`; auto-on for a TTY, `<env>=1/0` forces on/off.
- Standalone: `ProgressBar(total, options=..., env="PROGRESS_BAR")` then `start / begin(i, name) / record("ok"|"fail") / say(line) / stop / redraw(end="\n")`.
- Detail lines keep the `[i/N] STATUS  name  detail` format so a runner can parse progress from them.
- `FractionBar` (`common/tests/test_all.py`) shows the subclass pattern: the current cell fills from a child's own progress.
- Full API: `testlib/test.md`.

## Markdown docs

- Concise, simple, effective: tables over prose, one idea per line, no filler — a human must be able to skim quickly.
- English everywhere: code, comments, docstrings, docs.
- One doc per topic (`README.md`, `INSTALL.md`, `testlib/test.md`); link instead of repeating.

## Git and portability

- `common/` is a submodule: keep it project-agnostic — relative discovery (`parents[2]`), never hardcoded or project-specific paths.
- **Never `git commit` or `git push` without explicit user authorization** — edits stay uncommitted in the working tree; committing and pushing are always the user's call.
- Deployment-specific files are never committed: `router.yaml`, `filters/`, runtime YAML under `~/Documents/`.
- Placeholders (`#PROJECT_PATH#`, `#LOG_PATH#`, `#PYTHON_PATH#`, `#USER#`) are kept in repo files; `linux/install.sh` fills them only in the rendered copies installed under `/etc/systemd/system/`.