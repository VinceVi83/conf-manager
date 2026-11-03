import sys
import logging
import yaml
import shutil
from enum import Enum
import socket
import json
import threading
import requests
import secrets
import urllib3
import asyncio
from fastmcp import Client
from pathlib import Path
from datetime import datetime, timedelta

project_root = Path(__file__).parent.parent
from types import SimpleNamespace

logger = logging.getLogger(__name__)

class Utils:
    """
    Collection of static utility methods for configuration traversal and network info.

    Provides helper functions commonly used across projects:
    - Deep attribute access for nested configuration objects
    - Local IP address detection

    All methods are static and can be called without instantiation.

    Usage:
        value = Utils.deep_getattr(cfg, 'section.sub.key', 'default')
        ip = Utils.get_local_ip()
    """
    @staticmethod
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
    def get_local_ip():
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(('8.8.8.8', 80))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except Exception:
            return '127.0.0.1'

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
    def send_discord_notification(message, channel=None, files=None):
        if getattr(cfg, 'discord', None) is None:
            logger.info("Discord not configured")
            return
        def post_request():
            try:
                if channel is not None:
                    channel_name = channel
                else:
                    channel_name = cfg.discord.channel
                payload = {
                    "channel_name": channel_name,
                    "msg": message,
                    "attachments": files if files else []
                }
                logger.info(f"Sending Discord notification http://{cfg.discord.host}:{cfg.discord.port}/send")
                requests.post(f"http://{cfg.discord.host}:{cfg.discord.port}/send",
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
            print(f"Err JSON parseing: {e}")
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
    def add_cron_task(task_id: str, function: str, cron_param, description: str = "", args: list | None = None, hidden: str = "yes"):
        try:
            url = f"https://{cfg.agenda_task.host}:{cfg.agenda_task.port}/tasks"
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
    def add_oneshot_task(task_id: str, function: str, date_or_timestamp, description: str = "", args: list | None = None, hidden: str = "yes"):
        try:
            if isinstance(date_or_timestamp, (int, float)):
                run_date_str = datetime.fromtimestamp(date_or_timestamp).isoformat()
            else:
                run_date_str = str(date_or_timestamp)
            url = f"https://{cfg.agenda_task.host}:{cfg.agenda_task.port}/tasks"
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
    def create_vocal(text):
        base = cfg.sys.tts.rstrip("/")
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
    def play_announcement(file_path, location=None):
        try:
            payload = {
                "file_path": file_path,
                "location": location
            }
            response = requests.post(
                f"http://{cfg.multiroom.host}:{cfg.multiroom.port}/announcement",
                json=payload,
                timeout=15
            )
            response.raise_for_status()
            return response.json()
        except requests.RequestException as e:
            logger.error(f"play_announcement failed: {e}")
            return {"status": "error", "message": str(e)}
    
    @staticmethod
    def play_text_announcement(text, lang="fren", location=None):
        try:
            payload = {
                "text": text,
                "lang": lang,
            }
            if location is not None:
                payload["location"] = location

            response = requests.post(
                f"http://{cfg.multiroom.host}:{cfg.multiroom.port}/play_announcement",
                json=payload,
                timeout=15,
            )
            response.raise_for_status()
            return response.json()
        except requests.RequestException as e:
            logger.error(f"play_text_announcement failed: {e}")
            return {"status": "error", "message": str(e)}

    @staticmethod
    def send_command_multiroom(command: str, username: str = "system", origin: str | None = None):
        resp = requests.post(
            f"http://{cfg.multiroom.host}:{cfg.multiroom.port}/command",
            json={"username": username, "command": command, "origin": origin}
        )
        resp.raise_for_status()
        logger.info(resp.json())
        return resp.json()

    @staticmethod
    def call_ask(request_str: str) -> str:
        async def _call():
            async with Client(f"http://{cfg.dllb_skills.host}:{cfg.dllb_skills.port}/sse") as client:
                r = await client.call_tool("call_ask", {"request_str": request_str})
                return r.content[0].text
        return asyncio.run(_call())

    @staticmethod
    def call_mcp_tool(tool_name: str, **kwargs) -> str:
        async def _call():
            async with Client(f"http://{cfg.dllb_skills.host}:{cfg.dllb_skills.port}/sse") as client:
                r = await client.call_tool(tool_name, kwargs)
                return r.content[0].text
        return asyncio.run(_call())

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

    Features:
        - Recursive SimpleNamespace conversion for all nested dicts
        - Lists preserved as native Python lists (not converted)
        - Dict elements inside lists are recursively converted to SimpleNamespace
        - Dual attribute/dict access patterns
        - Compatible with hasattr(), getattr(), vars()

    Note:
        While flexible, consider standardizing on one access pattern 
        (preferably attribute-style) for consistency in your codebase.
        Lists are intentionally kept as lists for natural iteration and indexing.
        WARNING: Read-only. Do not modify attributes after loading.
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
    Configuration loader with automatic detection of local or user directory.

    Handles config file discovery, initialization, and loading with fallback:
        1. Look for config_example.yaml in project root → template reference
        2. Runtime config lives at ~/Documents/<project>/config.yaml
        3. If config.yaml is missing, auto-copy from config_example.yaml
        4. If config_example.yaml is also missing, create it with defaults in both:  
            - project root (template)
            - ~/Documents/<project>/ (runtime)
    Attributes:
        dir_name (str): Project name from parent directory
        CONFIG_FILE (Path): Target config file path

    Usage:
        from config import cfg # in your modules to access configuration values.
        # WARNING: self.cfg should be used as read-only, do not modify attributes after loading
    """

    def __init__(self, standalone=True):
        if Path(__file__).resolve().parent.name == 'common':
            self.project_root = Path(__file__).resolve().parent.parent
        else:
            self.project_root = Path(__file__).resolve().parent

        self.dir_name = self.project_root.name
        self.BASE_DIR = Path.home() / 'Documents' / self.dir_name
        self.AGENTS_DIR = self.BASE_DIR / 'agents'
        self.CONFIG_FILE = self.BASE_DIR / 'config.yaml'
        self.template_config = self.project_root / 'config_example.yaml'
        self.template_agents = self.project_root / 'agents'

        self.replacements = {}
        self._setup_files()
        self._update_configs_and_agents()
        yaml_data = self._load_yaml()
        self.cfg = self.dict_to_namespace(yaml_data)
        self._load_user_configs()
        self.cfg.replacements = self.replacements
        self.cfg.agents = self._load_agents()
        self.cfg.project_dir = self.project_root
        self.cfg.config_dir = self.BASE_DIR
        self.cfg.lanip = Utils.get_local_ip()
        self.cfg.debug = False

    def _merge_all_configs(self):
        merged_config = {}

        if self.CONFIG_FILE.exists():
            with open(self.CONFIG_FILE, 'r', encoding='utf-8') as f:
                merged_config = yaml.safe_load(f) or {}

        if self.template_config.exists():
            with open(self.template_config, 'r', encoding='utf-8') as f:
                template_config = yaml.safe_load(f) or {}
            for key, value in template_config.items():
                if key not in merged_config:
                    merged_config[key] = value

        for config_file in self.project_root.rglob('config_example.yaml'):
            if config_file == self.template_config:
                continue

            rel_path = config_file.relative_to(self.project_root)
            if 'template' in str(rel_path):
                continue

            parts = list(rel_path.parts)
            parent_name = parts[-2] if len(parts) >= 2 else "root"

            with open(config_file, 'r', encoding='utf-8') as f:
                plugin_config = yaml.safe_load(f) or {}

            if parent_name not in merged_config:
                merged_config[parent_name] = {}
            for key, value in plugin_config.items():
                if key not in merged_config[parent_name]:
                    merged_config[parent_name][key] = value

        new_content = yaml.dump(merged_config, default_flow_style=False, allow_unicode=True, sort_keys=False)
        if self.CONFIG_FILE.exists():
            with open(self.CONFIG_FILE, 'r', encoding='utf-8') as f:
                existing_content = f.read()
            if new_content.strip() == existing_content.strip():
                return
        with open(self.CONFIG_FILE, 'w', encoding='utf-8') as f:
            f.write(new_content)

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

    def _load_yaml(self):
        with open(self.CONFIG_FILE, 'r', encoding='utf-8') as f:
            data = yaml.safe_load(f) or {}
        self._extract_replacements(data)
        return data

    def _extract_replacements(self, data):
        self.replacements = {}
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


def setup_logging():
    log_dir = cfg.config_dir
    log_dir.mkdir(parents=True, exist_ok=True)
    date_format = '%y%m%d:%H:%M:%S'
    if getattr(cfg, 'verbose', False):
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
    if getattr(cfg, 'debug', False):
        root_logger.setLevel(logging.DEBUG)
    else:
        root_logger.setLevel(logging.INFO)

    root_logger.handlers = []
    root_logger.addHandler(console_handler)
    root_logger.addHandler(file_handler)
    logging.getLogger('uvicorn').setLevel(logging.WARNING)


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
    cfg.display()
    # Utils.call_ask("Eteindre la lumière dans la cuisine")
    # path = Utils.create_vocal("test")
    print(json.loads(Utils.call_mcp_tool("get_next_concert")))
