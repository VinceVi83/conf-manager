import sys
import logging
import yaml
from typing import Any
import shutil
from enum import Enum
import socket
import json
import threading
import requests
import secrets
import urllib3
import asyncio
import inspect
import time
from functools import wraps
from fastmcp import Client
from pathlib import Path
from datetime import datetime, timedelta

project_root = Path(__file__).parent.parent
from types import SimpleNamespace

logger = logging.getLogger(__name__)
_logging_configured = False

from pathlib import Path

def get_local_ip():
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(('8.8.8.8', 80))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except Exception:
            return '127.0.0.1'

def deep_getattr(obj, path, default=None):
    if not path:
        return obj
    parts = path.split('.')
    current = obj
    for part in parts:
        if current is None:
            return default
        try:
            current = getattr(current, part)
        except AttributeError:
            return default
    return current

class LocalFilesFilter(logging.Filter):
    
    def __init__(self):
        super().__init__()
        self.local_files = set()
        root_dir = Path(__file__).resolve().parent.parent
        for path in root_dir.rglob('*.py'):
            if '__pycache__' in path.parts:
                continue
            if any(part.startswith('.') for part in path.parts):
                continue
            self.local_files.add(path.name)

    def filter(self, record):
        return record.filename in self.local_files

class Config:
    def __init__(self, path: Path):
        self.path = Path(path)
        if not self.path.exists():
            raise FileNotFoundError(f"Config introuvable : {self.path}")
        with open(self.path) as f:
            self.data = yaml.safe_load(f) or {}

    def get(self, dotted, default=None):
        cur = self.data
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

FEATURES = {
    'discord':       ['common.discord.host', 'common.discord.port', 'common.discord.channel'],
    'multiroom':     ['common.multiroom.host', 'common.multiroom.port'],
    'dynamic_mcp':   ['common.dllb_skills.host', 'common.dllb_skills.port'],
    'vocal':         ['common.multiroom.tts'],
    'agenda':        ['common.agenda_task.host', 'common.agenda_task.port'],
    'code27_bridge': ['common.code27.ip', 'common.code27.bridge_ip', 'common.code27.bridge_port'],
    'wol':           ['common.llm_gateway.server_mac', 'common.llm_gateway.wakeup_port', 'common.llm_gateway.server_ip', 'common.llm_gateway.port'],
}

_feature_status: dict[str, dict] = {}

class CfgConfig(SimpleNamespace):
    """
    Configuration container built on SimpleNamespace with dict-like access support.

    Provides dual access patterns for configuration values:
    - Attribute-style: cfg.section.key
    - Dict-style: cfg.section['key']

    All configuration data is recursively converted to SimpleNamespace,
    enabling nested access like cfg.dico2.dico_dico.key1.
    Lists are preserved as-is.

    Usage:
        cfg = CfgConfig()
        cfg.load_from_file('config.yml')

        # Attribute access
        token = cfg.discord.token

        # Dict access  
        token = cfg.discord['token']

        # Iteration
        for key, value in vars(cfg.section).items():
            print(f'{key}: {value}')

        # Back to plain dict (for JSON / serialization)
        cfg.common.discord.to_dict()

    Features:
        - Recursive SimpleNamespace conversion for all nested dicts
        - Lists preserved as native Python lists (not converted)
        - Dict elements inside lists are recursively converted to SimpleNamespace
        - Dual attribute/dict access patterns
        - Compatible with hasattr(), getattr(), vars()

    Note:
        Prefer attribute-style access for consistency across the codebase.
        WARNING: it should be Read-only. Avoid to modify attributes after loading.
        Do not use as a setter or treat as global mutable state.
    """

    def __repr__(self):
        return self._format_object(self)

    def _format_object(self, obj, indent_level=0):
        spacing = '  ' * indent_level
        if isinstance(obj, (SimpleNamespace, CfgConfig)):
            items = vars(obj).items()
            if not items:
                return '{}'
            lines = ['{']
            for k, v in items:
                formatted_value = self._format_object(v, indent_level + 1)
                lines.append(spacing + '  ' + '"' + k + '": ' + formatted_value + ',')
            lines[-1] = lines[-1].rstrip(',')
            lines.append(spacing + '}')
            return '\n'.join(lines)
        if isinstance(obj, list):
            if not obj:
                return '[]'
            items = []
            for item in obj:
                items.append(self._format_object(item, indent_level + 1))
            return '[\n' + spacing + '  ' + (',\n' + spacing + '  ').join(items) + '\n' + spacing + ']'
        if isinstance(obj, str):
            return '"' + obj + '"'
        if obj is None:
            return 'null'
        if isinstance(obj, bool):
            return 'true' if obj else 'false'
        return str(obj)

    def to_dict(self):
        result = {}
        for k, v in vars(self).items():
            if isinstance(v, (CfgConfig, SimpleNamespace)):
                result[k] = self._to_dict_recursive(v)
            elif isinstance(v, list):
                result[k] = self._list_to_dict(v)
            else:
                result[k] = v
        return result

    def _to_dict_recursive(self, obj):
        if isinstance(obj, (CfgConfig, SimpleNamespace)):
            return {k: self._to_dict_recursive(v) for k, v in vars(obj).items()}
        elif isinstance(obj, list):
            return self._list_to_dict(obj)
        return obj

    def _list_to_dict(self, lst):
        result = []
        for item in lst:
            if isinstance(item, (CfgConfig, SimpleNamespace)):
                result.append({k: self._to_dict_recursive(v) for k, v in vars(item).items()})
            elif isinstance(item, list):
                result.append(self._list_to_dict(item))
            else:
                result.append(item)
        return result

    def __getitem__(self, key):
        if hasattr(self, key):
            return getattr(self, key)
        raise KeyError(f'"{key}" not found in configuration')

    def __contains__(self, key):
        return hasattr(self, key)

    def get(self, key, default=None):
        return getattr(self, key, default)

    def display(self, indent=0):
        def make_serializable(obj):
            if isinstance(obj, Path):
                return str(obj)
            elif isinstance(obj, type) and issubclass(obj, Enum):
                return str(obj)
            elif isinstance(obj, Enum):
                return obj.name
            elif isinstance(obj, (CfgConfig, SimpleNamespace)):
                return {k: make_serializable(v) for k, v in vars(obj).items()}
            elif isinstance(obj, list):
                return [make_serializable(item) for item in obj]
            elif isinstance(obj, dict):
                return {k: make_serializable(v) for k, v in obj.items()}
            return obj
        
        serializable = make_serializable(self.to_dict())
        logger.info(json.dumps(serializable, indent=2, ensure_ascii=False))

class ConfManager:
    """
    Configuration loader with automatic mode detection.

    Mode is decided from this file's location:
        - inside a 'common/' dir  → common mode (submodule)
        - otherwise               → standalone mode

    Initialization pipeline:
        1. create BASE_DIR / users/, bootstrap config files
        2. merge configs (root + submodules/plugins) and copy agents + user configs
        3. load CONFIG_FILE, build self.cfg (CfgConfig)
        4. setup_logging() → console + BASE_DIR/debug.log
        5. build self.example / self.user and compute FEATURES status (ON/OFF)

    Merging never overwrites existing user values (see _merge_missing).
    In standalone mode, cfg.common holds the project config.
    In common mode, cfg holds the project config and cfg.common holds alisu_config.

    Usage:
        from common.conf_manager import cfg, Utils
        Utils.feature_enabled('discord')

        # WARNING: cfg should be read-only. Avoid to modify attributes after loading.
        # Do not use it as a setter or as global mutable state.
    """

    def __init__(self):
        if Path(__file__).resolve().parent.name == 'common':
            self.standalone = False
            self.project_root = Path(__file__).resolve().parent.parent
        else:
            self.standalone = True
            self.project_root = Path(__file__).resolve().parent

        self.dir_name = self.project_root.name
        self.BASE_DIR = Path.home() / 'Documents' / self.dir_name
        self.AGENTS_DIR = self.BASE_DIR / 'agents'
        self.COMMON_DIR = Path.home() / 'Documents' / 'alisu_config'
        self.COMMON_CONFIG_FILE = self.COMMON_DIR / 'config.yaml'
        self.CONFIG_FILE = self.COMMON_CONFIG_FILE if self.standalone else self.BASE_DIR / 'config.yaml'
        self.template_config = self.project_root / 'config_example.yaml'
        self.common_template_config = self.project_root / 'common' / 'config_example.yaml'
        self.template_agents = self.project_root / 'agents'

        self.replacements = {}
        self._setup_files()
        self._update_configs_and_agents()
        yaml_data = self._load_yaml()
        self.cfg = CfgConfig()

        if self.standalone:
            self.cfg.common = self.dict_to_namespace(yaml_data)
            self._load_user_configs()
        else:
            self.cfg = self.dict_to_namespace(yaml_data)
            self._load_user_configs()
            common_yaml = self._load_common_yaml()
            self.cfg.common = self.dict_to_namespace(common_yaml)

        self.cfg.NOT_CONFIGURED = {"status": "not_configured"}
        self.cfg.project_dir = self.project_root
        self.cfg.config_dir = self.BASE_DIR
        self.setup_logging()
        self.cfg.replacements = self.replacements
        self.cfg.agents = self._load_agents()
        self.cfg.lanip = get_local_ip()
        self.cfg.debug = False

        if self.standalone:
            self.example = Config(self.template_config)
            self.user    = Config(self.COMMON_CONFIG_FILE)
            logger.info(f"ConfManager initialized in standalone mode for {self.dir_name}")
        else:
            self.example = Config(self.common_template_config)
            self.user    = Config(self.COMMON_CONFIG_FILE)
            logger.info(f"ConfManager initialized in common mode for {self.dir_name}")
        self._compute_feature_status()
        self.check_all()

    def check_all(self):
        logger.info(f"── Features ──")
        for name, info in _feature_status.items():
            if info['enabled']:
                logger.info(f"[config] ✅ ON  {name}")
            else:
                logger.info(f"[config] ❌ OFF {name}")
                for msg in info['missing']:
                    logger.info(f"           └─ {msg}")
                for msg in info['defaults']:
                    logger.info(f"           └─ {msg}")

    def _compute_feature_status(self):
        global _feature_status
        _feature_status = {}
        for name, keys in FEATURES.items():
            missing, defaults = [], []
            for k in keys:
                yaml_key     = k[len('common.'):] if k.startswith('common.') else k
                runtime_val  = deep_getattr(self.cfg, k, None)
                template_val = self.example.get(yaml_key)
                if runtime_val in (None, "", []):
                    missing.append(f"{k} : vide")
                elif template_val is not None and runtime_val == template_val:
                    defaults.append(f"{k} : = défaut ({template_val!r})")
            _feature_status[name] = {
                'enabled':  not missing and not defaults,
                'missing':  missing,
                'defaults': defaults,
            }
    def setup_logging(self):
        global _logging_configured
        if _logging_configured:
            return
        _logging_configured = True

        log_dir = self.cfg.config_dir
        log_dir.mkdir(parents=True, exist_ok=True)
        date_format = '%y%m%d:%H:%M:%S'
        if getattr(self.cfg, 'verbose', False):
            log_format = '[%(asctime)s][%(filename)s][%(funcName)s](%(levelname)s): %(message)s'
        else:
            log_format = '[%(asctime)s][%(funcName)s](%(levelname)s): %(message)s'

        formatter = logging.Formatter(fmt=log_format, datefmt=date_format)
        local_filter = LocalFilesFilter()
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setFormatter(formatter)
        console_handler.addFilter(local_filter)
        file_handler = logging.FileHandler(log_dir / 'debug.log', mode='a', encoding='utf-8')
        file_handler.setFormatter(formatter)
        file_handler.addFilter(local_filter)
        root_logger = logging.getLogger()
        root_logger.setLevel(logging.DEBUG if getattr(self.cfg, 'debug', False) else logging.INFO)
        root_logger.handlers = []
        root_logger.addHandler(console_handler)
        root_logger.addHandler(file_handler)
        logging.getLogger('uvicorn').setLevel(logging.WARNING)

    @staticmethod
    def _merge_missing(existing, template):
        """Recursively add absent template values without replacing user values."""
        if not isinstance(existing, dict) or not isinstance(template, dict):
            return existing
        for key, value in template.items():
            if key not in existing:
                existing[key] = value
            elif isinstance(existing[key], dict) and isinstance(value, dict):
                ConfManager._merge_missing(existing[key], value)
        return existing

    @staticmethod
    def _read_yaml(path):
        with open(path, 'r', encoding='utf-8') as f:
            data = yaml.safe_load(f) or {}
        if not isinstance(data, dict):
            logger.warning(f"Expected a YAML mapping in {path}; treating it as empty")
            return {}
        return data

    @staticmethod
    def _write_yaml(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        new_content = yaml.dump(data, default_flow_style=False, allow_unicode=True, sort_keys=False)
        existing_content = ''
        if path.exists():
            with open(path, 'r', encoding='utf-8') as f:
                existing_content = f.read()
        if new_content.strip() != existing_content.strip():
            with open(path, 'w', encoding='utf-8') as f:
                f.write(new_content)

    def _merge_all_configs(self):
        merged_config = self._read_yaml(self.CONFIG_FILE) if self.CONFIG_FILE.exists() else {}

        if self.template_config.exists():
            self._merge_missing(merged_config, self._read_yaml(self.template_config))
        for config_file in self.project_root.rglob('config_example.yaml'):
            if config_file == self.template_config or config_file == self.common_template_config:
                continue
            rel_path = config_file.relative_to(self.project_root)
            if 'template' in str(rel_path):
                continue
            parts = list(rel_path.parts)
            parent_name = parts[-2] if len(parts) >= 2 else 'root'
            plugin_config = self._read_yaml(config_file)
            if parent_name not in merged_config or not isinstance(merged_config[parent_name], dict):
                merged_config.setdefault(parent_name, {})
                if not isinstance(merged_config[parent_name], dict):
                    continue
            self._merge_missing(merged_config[parent_name], plugin_config)
        self._write_yaml(self.CONFIG_FILE, merged_config)

    def _merge_common_config(self):
        template_path = self.common_template_config
        if not template_path.exists():
            template_path = self.template_config

        if not template_path.exists():
            logger.warning(
                "No template found for common config (checked %s and %s); skipping",
                self.common_template_config, self.template_config,
            )
            return
        common = self._read_yaml(self.COMMON_CONFIG_FILE) if self.COMMON_CONFIG_FILE.exists() else {}
        self._merge_missing(common, self._read_yaml(template_path))
        self._write_yaml(self.COMMON_CONFIG_FILE, common)

    def _load_common_yaml(self):
        if not self.COMMON_CONFIG_FILE.exists():
            return {}
        return self._read_yaml(self.COMMON_CONFIG_FILE)

    def _copy_all_agents(self):
        self.AGENTS_DIR.mkdir(parents=True, exist_ok=True)

        for agents_dir in self.project_root.rglob('agents'):
            if not agents_dir.is_dir():
                continue

            rel_path = agents_dir.relative_to(self.project_root)
            if 'template' in str(rel_path):
                continue

            parts = list(rel_path.parts)

            if len(parts) == 1 and parts[0] == 'agents':
                prefix = ''
            elif len(parts) >= 2 and parts[-1] == 'agents':
                prefix = parts[-2] + '_'
            else:
                prefix = 'unknown_'

            for item in agents_dir.iterdir():
                if item.is_file() and item.suffix == '.md':
                    dest = self.AGENTS_DIR / (prefix + item.name)
                    if dest.exists():
                        logger.info(f"Agent already present, keep : {dest.name}")
                        continue
                    shutil.copy2(item, dest)
                elif item.is_dir():
                    dest = self.AGENTS_DIR / (prefix + item.name)
                    if not dest.exists():
                        shutil.copytree(item, dest)
                        continue
                    for src_file in item.rglob('*.md'):
                        rel = src_file.relative_to(item)
                        target = dest / rel
                        if target.exists():
                            logger.info(f"Agent already present, keep : {target.name}")
                            continue
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(src_file, target)

    def _load_user_configs(self):
        users_dir = self.BASE_DIR / 'users'
        if users_dir.exists():
            for yaml_file in users_dir.glob('*.yaml'):
                user_name = yaml_file.stem
                with open(yaml_file, 'r', encoding='utf-8') as f:
                    user_config = yaml.safe_load(f) or {}
                setattr(self.cfg, user_name, self.dict_to_namespace(user_config))

        for yaml_file in self.project_root.rglob('user_config.yaml'):
            user_name = yaml_file.stem

            with open(yaml_file, 'r', encoding='utf-8') as f:
                user_config = yaml.safe_load(f) or {}
            setattr(self.cfg, user_name, self.dict_to_namespace(user_config))

    def _update_configs_and_agents(self):
        self._merge_all_configs()
        self._merge_common_config()
        self._copy_all_agents()
        self._copy_user_configs()

    def _copy_user_configs(self):
        users_dir = self.BASE_DIR / 'users'
        users_dir.mkdir(parents=True, exist_ok=True)

        for yaml_file in self.project_root.rglob('user_config.yaml'):
            if 'template' in str(yaml_file.relative_to(self.project_root)):
                continue
            dest = users_dir / yaml_file.name
            shutil.copy2(yaml_file, dest)

    def _setup_files(self):
        if not self.BASE_DIR.exists():
            self.BASE_DIR.mkdir(parents=True, exist_ok=True)

        users_dir = self.BASE_DIR / 'users'
        users_dir.mkdir(parents=True, exist_ok=True)

        if not self.CONFIG_FILE.exists():
            config_files_exist = any(
                f.name == 'config_example.yaml'
                for f in self.project_root.rglob('*')
            )
            if config_files_exist:
                self._update_configs_and_agents()
            else:
                if not self.CONFIG_FILE.exists():
                    self._create_default_config()
                self._update_configs_and_agents()

    def _create_default_config(self):
        default_config_dict = {
            'key1': 'value',
            'dico': {'key1': None, 'key2': None},
            'dico2': {
                'key1': True,
                'key2': False,
                'dico_dico': {'key1': True, 'key2': None}
            },
            'key2': False,
            'my_list': ['item1', 'item2', 'item3'],
            'servers': [
                {'host': '192.168.1.1', 'port': 8080},
                {'host': '192.168.1.2', 'port': 9090}
            ],
            'mixed_config': {
                'names': ['alice', 'bob', 'charlie'],
                'active': True,
                'details': {'logs': ['error.log', 'access.log'], 'retention': 30}
            }
        }
        if not self.template_config.exists():
            with open(self.template_config, 'w', encoding='utf-8') as f:
                yaml.dump(default_config_dict, f, default_flow_style=False, allow_unicode=True)
            logger.info(f'Template config created: {self.template_config}')
        with open(self.CONFIG_FILE, 'w', encoding='utf-8') as f:
            yaml.dump(default_config_dict, f, default_flow_style=False, allow_unicode=True)

    def _is_placeholder(self, value):
        return isinstance(value, str) and value.strip().startswith("<") and value.strip().endswith(">")

    def _strip_placeholders(self, d):
        for key, value in list(d.items()):
            if isinstance(value, dict):
                self._strip_placeholders(value)
            if self._is_placeholder(value):
                del d[key]

    def _load_yaml(self):
        with open(self.CONFIG_FILE, 'r', encoding='utf-8') as f:
            data = yaml.safe_load(f) or {}
        self._strip_placeholders(data)
        self._extract_replacements(data)
        return data

    def _extract_replacements(self, data):
        self._collect_replacements(data)

    def _collect_replacements(self, data):
        if isinstance(data, dict):
            for key, value in data.items():
                if key.startswith('REPLACE_'):
                    self.replacements[key] = value
                self._collect_replacements(value)
        elif isinstance(data, list):
            for item in data:
                self._collect_replacements(item)

    def _load_agents(self):
        agents = CfgConfig()
        self._load_markdown_agents(self.AGENTS_DIR, agents)
        return agents

    def _apply_replacements(self, content):
        if not hasattr(self, 'replacements') or not self.replacements:
            return content
        for key, value in self.replacements.items():
            if isinstance(value, list):
                replacement = ', '.join(str(v) for v in value)
            else:
                replacement = str(value)
            content = content.replace(key, replacement)
        return content

    def _load_markdown_agents(self, agents_dir, agents):
        for md_file in agents_dir.rglob('*.md'):
            with open(md_file, 'r', encoding='utf-8') as f:
                content = f.read().strip()
                content = self._apply_replacements(content)
                setattr(agents, md_file.stem, content)

    @staticmethod
    def dict_to_namespace(data):
        if isinstance(data, dict):
            return CfgConfig(**{k: ConfManager.dict_to_namespace(v) for k, v in data.items()})
        elif isinstance(data, list):
            return [ConfManager.dict_to_namespace(item) if isinstance(item, dict) else item for item in data]
        return data

_config_manager = ConfManager()
cfg = _config_manager.cfg

def feature(name, default=cfg.NOT_CONFIGURED):
    """Skip a function safely unless its named configuration feature is ready."""
    def decorator(func):
        def _check(func_name):
            ok, reason = Utils.feature_check(name)
            if not ok:
                logger.warning("Feature '%s' inactive — %s (skip %s)", name, reason, func_name)
            return ok

        if inspect.iscoroutinefunction(func):
            @wraps(func)
            async def async_wrapper(*args, **kwargs):
                if not _check(func.__name__):
                    return default
                return await func(*args, **kwargs)
            return async_wrapper

        @wraps(func)
        def wrapper(*args, **kwargs):
            if not _check(func.__name__):
                return default
            return func(*args, **kwargs)
        return wrapper
    return decorator

def requires_screen(timeout_attr: int = 30, settle: float = 0.25, skip_at_night: bool = True):
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            if Utils.code27_is_available(timeout_attr):
                return func(*args, **kwargs)

            if skip_at_night and Utils.is_night_mode():
                logger.info("NightMode: %s skipped", func.__name__)
                return "NightMode"

            Utils.code27_activate(True, timeout_attr)
            time.sleep(settle)
            if not Utils.code27_is_available(timeout_attr):
                logger.warning("code27 unavailable after wake-up (skip %s)", func.__name__)
                Utils.code27_activate(False, timeout_attr)
                return "Unavailable"
            try:
                return func(*args, **kwargs)
            finally:
                Utils.code27_activate(False, timeout_attr)
        return wrapper
    return decorator

class Utils:
    """
    Collection of static helpers: feature gating, JSON parsing, and
    network calls to the project's services (discord, multiroom, agenda, MCP).

    All methods are static — call them as Utils.<method>(...), no instance needed.

    Feature-gated methods are decorated with @feature("<name>") and are
    skipped (returning a default, e.g. '' or cfg.NOT_CONFIGURED) when the
    corresponding feature is disabled by ConfManager's feature status.

    Feature helpers:
        Utils.is_configured('common.discord.host')  -> bool
        Utils.feature_enabled('discord')            -> bool
        Utils.feature_check('discord')              -> (enabled, reason)
        Utils.feature_report()                      -> {name: {...}}
        Utils.log_features()                        -> report (logged)

    Serialization helpers:
        Utils.str_to_dict('{"a":1}')                -> dict | None
        Utils.extract_llm_response(payload)         -> str | None
        Utils.format_result({'a':1,'b':2})          -> 'a:1,b:2'

    Network:
        Utils.get_server_ip()                       -> local outbound IP

    Gated service calls (see FEATURES for the required keys):
        @feature('discord')      send_discord_notification(message, channel=None, files=None)
        @feature('multiroom')    play_announcement(file_path, location=None)
        @feature('multiroom')    play_text_announcement(text, lang='fren', location=None)
        @feature('multiroom')    send_command_multiroom(command, username='system', origin=None)
        @feature('vocal')        create_vocal(text) -> wav path ('' if disabled)
        @feature('agenda')       add_cron_task(task_id, function, cron_param, description='', args=None, hidden='yes')
        @feature('agenda')       add_oneshot_task(task_id, function, date_or_timestamp, description='', args=None, hidden='yes')
        @feature('dynamic_mcp')  call_ask(request_str) -> str ('' if disabled)
    """

    NIGHT_START = 22
    NIGHT_END = 7

    @staticmethod
    def is_configured(path):
        """Return whether a dotted path exists and has a non-empty value."""
        value = deep_getattr(cfg, path, None)
        return value is not None and value != ''

    @staticmethod
    def feature_check(name):
        """Return (enabled, reason). reason explains why it is disabled."""
        if name not in FEATURES:
            return False, f"feature '{name}' inconnue"
        info = _feature_status.get(name)
        if info is None:
            return False, "statut non calculé (ConfManager pas encore initialisé)"
        if info['enabled']:
            return True, "actif"
        parts = []
        if info['missing']:
            parts.append("vide: " + ", ".join(info['missing']))
        if info['defaults']:
            parts.append("valeur par défaut non modifiée: " + ", ".join(info['defaults']))
        return False, "; ".join(parts) or "inactive"

    @staticmethod
    def feature_enabled(name):
        return Utils.feature_check(name)[0]

    @staticmethod
    def feature_report():
        return {name: {'enabled': Utils.feature_enabled(name),
                       'paths': list(paths),
                       'missing': [path for path in paths if not Utils.is_configured(path)]}
                for name, paths in FEATURES.items()}

    @staticmethod
    def log_features():
        report = Utils.feature_report()
        for name, details in report.items():
            logger.info("Feature %s: %s (missing: %s)", name,
                        'enabled' if details['enabled'] else 'not configured',
                        ', '.join(details['missing']) or 'none')
        return report

    @staticmethod
    def format_result(result):
        if isinstance(result, dict):
            try:
                formatted_items = []
                for k, v in result.items():
                    formatted_items.append(f"{k}:{v}")
                return ",".join(formatted_items)
            except Exception:
                return str(result)
        return str(result)

    @staticmethod
    def get_server_ip():
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
        except Exception:
            ip = "127.0.0.1"
        finally:
            s.close()
        return ip

    @staticmethod
    @feature("discord")
    def send_discord_notification(message, channel=None, files=None):
        def post_request():
            try:
                if channel is not None:
                    channel_name = channel
                else:
                    channel_name = cfg.common.discord.channel
                payload = {
                    "channel_name": channel_name,
                    "msg": message,
                    "attachments": files if files else []
                }
                logger.info(f"Sending Discord notification http://{cfg.common.discord.host}:{cfg.common.discord.port}/send")
                requests.post(f"http://{cfg.common.discord.host}:{cfg.common.discord.port}/send",
                              json=payload,
                              timeout=5)
            except Exception as e:
                logger.error(f"Discord notification failed: {e}")
        threading.Thread(target=post_request, daemon=False).start()

    @staticmethod
    def str_to_dict(json_str):
        try:
            return json.loads(json_str)
        except json.JSONDecodeError as e:
            logger.error(f"Err JSON parseing: {e}")
            return None

    @staticmethod
    def extract_llm_response(json_data):
        try:
            if isinstance(json_data, dict):
                return json_data.get('content')
            if isinstance(json_data, (str, bytes, bytearray)):
                data = json.loads(json_data)
                if isinstance(data, dict):
                    return data.get('content')
                return str(data)
            return None
        except (json.JSONDecodeError, TypeError, KeyError) as e:
            logger.error(f"Err JSON parsing: {e}")
            return None

    @staticmethod
    @feature("agenda")
    def add_cron_task(task_id: str, function: str, cron_param, description: str = "", args: list | None = None, hidden: str = "yes"):
        try:
            url = f"https://{cfg.common.agenda_task.host}:{cfg.common.agenda_task.port}/tasks"
            payload = {
                "id": task_id,
                "function": function,
                "trigger_type": "date",
                "description": description,
                "cron": cron_param,
                "run_date": None,
                "args": args if args else [],
                "status": "active",
                "state": "active",
                "skip_next": [],
                "hidden": hidden
            }
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
            response = requests.post(url, json=payload, timeout=5, verify=False)
            return response.json()
        except Exception as e:
            logger.error(f"Failed to add oneshot task {task_id}: {str(e)}")
            return {"success": False, "message": str(e)}

    @staticmethod
    @feature("agenda")
    def add_oneshot_task(task_id: str, function: str, date_or_timestamp, description: str = "", args: list | None = None, hidden: str = "yes"):
        try:
            if isinstance(date_or_timestamp, (int, float)):
                run_date_str = datetime.fromtimestamp(date_or_timestamp).isoformat()
            else:
                run_date_str = str(date_or_timestamp)
            url = f"https://{cfg.common.agenda_task.host}:{cfg.common.agenda_task.port}/tasks"
            payload = {
                "id": task_id,
                "function": function,
                "trigger_type": "date",
                "description": description,
                "cron": None,
                "run_date": run_date_str,
                "args": args if args else [],
                "status": "active",
                "state": "active",
                "skip_next": [],
                "hidden": hidden
            }
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
            response = requests.post(url, json=payload, timeout=5, verify=False)
            return response.json()
        except Exception as e:
            logger.error(f"Failed to add oneshot task {task_id}: {str(e)}")
            return {"success": False, "message": str(e)}

    @staticmethod
    @feature("vocal", default='')
    def create_vocal(text):
        base = cfg.common.multiroom.tts.rstrip("/")
        try:
            r = requests.post(
                f"{base}/audio_query",
                params={"text": text, "speaker": 3},
                timeout=10,
            )
            r.raise_for_status()
            q = r.json()

            r = requests.post(
                f"{base}/synthesis",
                params={"speaker": 3},
                json=q,
                timeout=30,
            )
            r.raise_for_status()
            wav = r.content
        except requests.RequestException:
            logger.exception("create_vocal failed")
            raise

        path = f"/tmp/vocal_{secrets.token_hex(8)}.wav"
        with open(path, "wb") as f:
            f.write(wav)
        logger.info(f"Vocal written: {path} ({len(wav)} bytes)")
        return path

    @staticmethod
    @feature("multiroom")
    def play_announcement(file_path, location=None):
        try:
            payload = {
                "file_path": file_path,
                "location": location
            }
            response = requests.post(
                f"http://{cfg.common.multiroom.host}:{cfg.common.multiroom.port}/announcement",
                json=payload,
                timeout=15
            )
            response.raise_for_status()
            return response.json()
        except requests.RequestException as e:
            logger.error(f"play_announcement failed: {e}")
            return {"status": "error", "message": str(e)}
    
    @staticmethod
    @feature("multiroom")
    def play_text_announcement(text, lang="fren", location=None):
        try:
            payload = {
                "text": text,
                "lang": lang,
            }
            if location is not None:
                payload["location"] = location

            response = requests.post(
                f"http://{cfg.common.multiroom.host}:{cfg.common.multiroom.port}/play_announcement",
                json=payload,
                timeout=15,
            )
            response.raise_for_status()
            return response.json()
        except requests.RequestException as e:
            logger.error(f"play_text_announcement failed: {e}")
            return {"status": "error", "message": str(e)}

    @staticmethod
    @feature("multiroom")
    def send_command_multiroom(command: str, username: str = "system", origin: str | None = None, reporting: bool = True):
        resp = requests.post(
            f"http://{cfg.common.multiroom.host}:{cfg.common.multiroom.port}/command",
            json={"username": username, "command": command, "origin": origin, "reporting": reporting}
        )
        resp.raise_for_status()
        logger.info(resp.json())
        return resp.json()

    @staticmethod
    @feature("wol", default=False)
    def send_wol() -> bool:
        gw = getattr(cfg.common, "llm_gateway", None)
        if gw is None:
            logger.error("send_wol: cfg.common.llm_gateway missing")
            return False

        mac = getattr(gw, "server_mac", None)
        port = getattr(gw, "wakeup_port", None)
        if not mac or not port:
            logger.error("send_wol: server_mac/wakeup_port missing")
            return False

        try:
            mac_hex = mac.replace(":", "").replace("-", "").replace(".", "")
            if len(mac_hex) != 12:
                raise ValueError(f"invalid MAC: {mac!r}")
            packet = b"\xff" * 6 + bytes.fromhex(mac_hex) * 16
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                s.sendto(packet, ("255.255.255.255", int(port)))
            logger.info("WOL sent: %s", mac)
            return True
        except Exception as e:
            logger.error("send_wol: %s", e, exc_info=True)
            return False


    @staticmethod
    @feature("wol", default=False)
    def shutdown_pc() -> bool:
        gw = getattr(cfg.common, "llm_gateway", None)
        if gw is None:
            logger.error("shutdown_pc: cfg.common.llm_gateway missing")
            return False

        ip = getattr(gw, "server_ip", None)
        port = getattr(gw, "port", None)
        if not ip or not port:
            logger.error("shutdown_pc: server_ip/port missing")
            return False

        try:
            r = requests.post(f"http://{ip}:{port}/shutdown", timeout=5)
            r.raise_for_status()
            logger.info("shutdown_pc OK: %s:%s", ip, port)
            return True
        except requests.exceptions.RequestException as e:
            logger.error("shutdown_pc: %s", e)
            return False

    @staticmethod
    @feature("dynamic_mcp", default='')
    def call_ask(request_str: str) -> str:
        client_class = Client
        if client_class is None:
            raise ImportError("fastmcp is required for Utils.call_ask")
        async def _call():
            async with client_class(f"http://{cfg.common.dllb_skills.host}:{cfg.common.dllb_skills.port}/sse") as client:
                r = await client.call_tool("call_ask", {"request_str": request_str})
                for item in r.content:
                    text = getattr(item, "text", None)
                    if isinstance(text, str):
                        return text
                logger.warning(f"call_ask returned no text content {r}")
                return "call_ask returned no text content"
        return asyncio.run(_call())

    @staticmethod
    @feature("dynamic_mcp", default='')
    def call_mcp_tool(tool_name: str, **kwargs) -> str:
        async def _call():
            async with Client(f"http://{cfg.common.dllb_skills.host}:{cfg.common.dllb_skills.port}/sse") as client:
                r = await client.call_tool(tool_name, kwargs)
                return r.content[0].text
        return asyncio.run(_call())

    @staticmethod
    def _code27_request(method: str, endpoint: str, payload: dict, timeout: int):
        url = f"http://{cfg.common.code27.bridge_ip}:{cfg.common.code27.bridge_port}/{endpoint}"
        try:
            resp = requests.request(method, url, json=payload, timeout=timeout + 10)
            if resp.status_code == 503:
                logger.warning("code27 %s skipped: %s", endpoint, resp.json().get("detail"))
                return None
            resp.raise_for_status()
            logger.debug(resp.json())
            return resp.json()
        except requests.exceptions.RequestException as e:
            logger.warning("code27 %s skipped: %s", endpoint, e)

    @staticmethod
    def _code27_post(endpoint: str, payload: dict, timeout: int):
        return Utils._code27_request("POST", endpoint, payload, timeout)

    @staticmethod
    def _code27_put(endpoint: str, payload: dict, timeout: int):
        return Utils._code27_request("PUT", endpoint, payload, timeout)

    @staticmethod
    @feature("code27_bridge")
    def code27_activate(on: bool, timeout: int = 30):
        return Utils._code27_put("screen", {"on": on}, timeout)

    @staticmethod
    @feature("code27_bridge")
    @requires_screen()
    def code27_tts(text: str, timeout: int = 180):
        return Utils._code27_post("speak", {"text": text, "timeout": timeout}, timeout)

    @staticmethod
    @feature("code27_bridge")
    @requires_screen()
    def code27_chat(text: str, timeout: int = 120, speech: str = "none"):
        return Utils._code27_post("chat", {"text": text, "timeout": timeout, "speech": speech}, timeout)

    @staticmethod
    @feature("code27_bridge")
    def code27_get_prompt_settings(timeout: int = 30):
        return Utils._code27_request("GET", "prompt-settings", None, timeout)

    @staticmethod
    @feature("code27_bridge")
    def code27_set_prompt_settings(settings: dict, timeout: int = 30):
        return Utils._code27_put("prompt-settings", {"settings": settings}, timeout)

    @staticmethod
    @feature("code27_bridge")
    def code27_get_capability_routes(timeout: int = 30):
        return Utils._code27_request("GET", "capability-routes", None, timeout)

    @staticmethod
    @feature("code27_bridge")
    def code27_get_system_prompt(timeout: int = 30):
        return Utils._code27_request("GET", "system-prompt", None, timeout)

    @staticmethod
    @feature("code27_bridge")
    def code27_set_system_prompt(system_prompt: str, timeout: int = 30):
        return Utils._code27_put("system-prompt", {"system_prompt": system_prompt}, timeout)

    @staticmethod
    @feature("code27_bridge")
    def code27_get_screen(timeout: int = 30):
        return Utils._code27_request("GET", "screen", None, timeout)

    @staticmethod
    @feature("code27_bridge")
    def code27_get_state(timeout: int = 30):
        return Utils._code27_request("GET", "state", None, timeout)

    @staticmethod
    def is_night_mode(now: datetime | None = None) -> bool:
        hour = (now or datetime.now()).hour
        return hour >= Utils.NIGHT_START or hour < Utils.NIGHT_END

    @staticmethod
    @feature("code27_bridge", default=False)
    def ping_codie(timeout: float = 1.0, port: int = 8081) -> bool:
        try:
            ip = cfg.common.code27.ip
            with socket.create_connection((ip, port), timeout=timeout):
                return True
        except Exception as e:
            logger.warning("ping_codie failed: %s: %s", type(e).__name__, e)
            return False

    @staticmethod
    @feature("code27_bridge", default=False)
    def code27_is_available(timeout: int = 30) -> bool:
        screen = Utils.code27_get_screen(timeout)
        state = Utils.code27_get_state(timeout)
        if not screen or not state:
            return False
        screen_on = screen.get("result", {}).get("on", False)
        blocked = state.get("result", {}).get("conversation_blocked", True)
        return screen_on and not blocked

    @staticmethod
    @feature("code27_bridge")
    @requires_screen()
    def code27_set_live_mode(timeout: int = 30):
        return Utils._code27_put("mode/live", {}, timeout)

    @staticmethod
    @feature("code27_bridge")
    @requires_screen()
    def code27_listen(timeout: int = 30):
        return Utils._code27_post("listen", {}, timeout)

    @staticmethod
    @feature("code27_bridge")
    def code27_toggle(timeout: int = 30):
        screen = Utils.code27_get_screen(timeout)
        if not screen:
            logger.warning("code27 toggle skipped: cannot read screen state")
            return None
        current = screen.get("result", {}).get("on")
        if current is None:
            logger.warning("code27 toggle skipped: missing 'on' in screen state")
            return None
        return Utils.code27_activate(not current, timeout)

def get_example_config():
    return {
        'key1': 'value',
        'dico': {'key1': 'value1', 'key2': 'value2'},
        'dico2': {
            'key1': True,
            'key2': False,
            'dico_dico': {'key1': 'value1', 'key2': 'value2'}
        },
        'key2': False,
        'my_list': ['item1', 'item2', 'item3'],
        'servers': [
            {'host1': '192.168.1.1', 'port': 8080},
            {'host2': '192.168.1.2', 'port': 9090}
        ],
        'mixed_config': {
            'names': ['alice', 'bob', 'charlie'],
            'active': True,
            'details': {'logs': ['error.log', 'access.log'], 'retention': 30}
        }
    }

if __name__ == "__main__":
    # cfg.display()
    Utils.send_discord_notification("Test discord")

    # Utils.add_cron_task("test_cron", "noop", "0 * * * *", description="cron test")
    # Utils.add_oneshot_task("test_oneshot", "noop", 0, description="oneshot test")
    # path = Utils.create_vocal("test")
    # print(path)
    # Utils.play_announcement(path)
    # Utils.play_text_announcement("test multiroom")
    # Utils.send_command_multiroom("Allume la lumière dans la cuisine")
    # Utils.call_ask("Eteint la lumière dans la cuisine")
    # Utils.code27_activate(False)
    # Utils.code27_chat("What time is it?", timeout=60, speech="none")
    # time.sleep(5)
    # Utils.code27_tts("Hello, this is a test", timeout=30)
    # time.sleep(5)
    # Utils.code27_chat("Allume la lumière dans la cuisine", timeout=60, speech="none")
    # time.sleep(5)
    # Utils.code27_chat("Eteint la lumière dans la cuisine", timeout=60, speech="none")
    Utils.code27_activate(True)

    # print(Utils.code27_get_prompt_settings())
    # print(Utils.code27_get_system_prompt())
    # print(Utils.code27_set_system_prompt("Tu es un assistant concis."))
    # print(Utils.code27_set_prompt_settings({"some_flag": True}))
    # print(Utils.code27_get_screen())
    # print(Utils.code27_get_state())
    # Utils.code27_set_live_mode()
