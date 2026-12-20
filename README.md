# Shared `common/` submodule

Git submodule shared across projects: YAML configuration manager, LLM clients and shared test utilities. How code is written here: see [`CONVENTIONS.md`](CONVENTIONS.md).

## conf_manager.py

Importing the module initialises the manager and exposes `cfg` (recursive YAML loaded as `CfgConfig`, a `SimpleNamespace` subclass) plus `Utils`. Filesystem side effects: runtime files under `~/Documents/` are created and merged on first import.

```python
from common.conf_manager import cfg, Utils

cfg.network.host                        # attribute access
cfg.network["host"]                     # dict access
Utils.is_configured("network.host")     # dotted-path check
Utils.feature_enabled("discord")        # feature gating
```

| Runtime path | Content |
|---|---|
| `~/Documents/<project>/config.yaml` | runtime config, merged from `<project>/config_example.yaml` |
| `~/Documents/alisu_config/config.yaml` | shared config (`cfg.common`), merged from `common/config_example.yaml` |
| `~/Documents/<project>/agents/` | Markdown agents copied from the repo, loaded as `cfg.agents.<name>` |
| `~/Documents/<project>/debug.log` | log file written by `setup_logging()` |

Merging never overwrites existing user values; `cfg` should be use as read-only after load.

## Features API

The configuration manager exposes services as named *features* — `discord` (notifications), `multiroom` (announcements/commands), `vocal` (TTS), `agenda` (scheduled tasks), `dynamic_mcp` (ask/MCP tools), `code27_bridge` (screen, chat, TTS), `wol` (wake/shutdown), `owui` (OpenWebUI proxy). Each feature is active once its YAML keys are set (declared in `FEATURES`), and the API gates calls on it: a disabled service is skipped safely instead of raising.

| API | Behaviour |
|---|---|
| `@feature("name")` | skip the function when the feature is disabled (returns its `default`) |
| `@requires_screen()` | wake the Code27 screen first; skipped at night |
| `Utils.feature_enabled("name")` | `True` when the feature is active |
| `Utils.feature_check("name")` | `(enabled, reason)` — why it is active or not |
| `Utils.is_configured("a.b.c")` | raw dotted-path check |
| `Utils.feature_report()` / `Utils.log_features()` | status of every feature at once |

## Clients and tests

| File | Role |
|---|---|
| `llm_client.py` | `LLMGatewayClient` singleton for the LLM/STT gateways (:58000 LLM + :58001 STT) with WOL; module-level `llm` built from `cfg.common.llm_gateway` |
| `owui_client.py` | `OpenWebUI` singleton for the OpenWebUI API (chats + completions, history kept server-side), the `[OW:<token>]` topic conventions, the conversation flow (resolve/ask/forward_choice) and PC presence/WOL handling like `llm_client`; module-level `owui` built from `cfg.common.owui` |
| `testlib/progress_bar.py` | colored progress bar engine — see `testlib/test.md` |
| `testlib/pytest_helpers.py` | pytest glue: `conftest_hooks()` |
| `test_conf_manager.py` | manual smoke test of cfg access |
| `tests/test_all.py` | master runner: discovers `<project>/tests/` (test_*.py + selftest.py), runs each part as a subprocess under one progress bar; part names as args filter |
| `tests/test_llm_client.py` | client suite: offline contract checks (monkeypatched singleton) + live integration against the running proxy + gateway (run from the repo root) |

Dependencies: Python 3.10+, PyYAML, requests, fastmcp.