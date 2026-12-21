"""Client for the OpenWebUI API: chats and completions, with server-side conversation memory."""

import asyncio
import logging
import re
import secrets
import socket
import time
import uuid
from urllib.parse import urlparse

import httpx

try:
    from common.conf_manager import cfg, feature, Utils  # type: ignore
except ImportError:
    from conf_manager import cfg, feature, Utils  # type: ignore

logger = logging.getLogger(__name__)

OWUI_TIMEOUT = 120.0
OWUI_COMPLETIONS_PATH = '/api/v1/chat/completions'
OWUI_FILES_PATH = '/api/v1/files/'
# The plain list endpoint skips foldered chats; include_folders keeps them visible.
OWUI_CHATS_LIST_PATH = '/api/v1/chats/?include_folders=true'
OWUI_WAKEUP_TIMEOUT = 180.0
OWUI_WAKEUP_POLL_INTERVAL = 2.0
OWUI_WOL_RESEND_INTERVAL = 5.0
OWUI_IDLE_THRESHOLD_S = 600
OWUI_TOKEN_PATTERN = r'(?i)\bOWToken\s*:\s*([0-9A-Za-z]+)'
OWUI_TEMPERATURE_DEFAULT = 0.7
OWUI_TEMPERATURE_FALLBACK = 0.6
OWUI_DEFAULT_SYSTEM_PROMPT = (
    'Réponses concises et efficaces, droit au but. Pas de préambule ni de remplissage. '
    "S'il y a un problème, une ambiguïté ou une information manquante : demander directement ce qui manque, sans détours. "
    "N'expliquer que si c'est nécessaire pour comprendre la réponse, ou si l'utilisateur le demande."
)


class OpenWebUI:
    """Singleton client for the OpenWebUI API (chats + completions + chat folders), its channel-topic conventions and PC presence/WOL handling."""

    _instance = None

    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self, timeout=OWUI_TIMEOUT):
        if getattr(self, '_initialized', False):
            return
        self.base_url = cfg.common.owui.url
        self.token = cfg.common.owui.token
        self.default_model = cfg.common.owui.model
        self.timeout = timeout
        parsed = urlparse(self.base_url)
        self.host = parsed.hostname
        self.port = parsed.port or (443 if parsed.scheme == 'https' else 80)
        self._wol_sent = False
        self._folder_id_cache = {}
        self._initialized = True
        if not self.token:
            logger.warning('OWUI_TOKEN is empty: set it in the owui section of alisu_config/config.yaml')

    def _tcp_check(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(2)
            return s.connect_ex((self.host, self.port)) == 0

    async def _ensure_online(self):
        if await asyncio.to_thread(self._tcp_check):
            self._wol_sent = False
            return True
        if not self._wol_sent:
            if not await asyncio.to_thread(Utils.send_wol):
                logger.warning('OpenWebUI PC offline and WOL unavailable: request not sent')
                return False
            self._wol_sent = True
        deadline = time.monotonic() + OWUI_WAKEUP_TIMEOUT
        last_wol = time.monotonic()
        while True:
            await asyncio.sleep(OWUI_WAKEUP_POLL_INTERVAL)
            if await asyncio.to_thread(self._tcp_check):
                self._wol_sent = False
                await asyncio.to_thread(Utils.keep_alive)
                await asyncio.to_thread(Utils.set_idle_threshold, OWUI_IDLE_THRESHOLD_S)
                await asyncio.to_thread(Utils.shutdown_pc)
                return True
            now = time.monotonic()
            if now - last_wol >= OWUI_WOL_RESEND_INTERVAL:
                # Resend the magic packet while waiting (one lost broadcast
                # must not waste the whole wakeup window), rpi-proxy convention.
                await asyncio.to_thread(Utils.send_wol)
                last_wol = now
            if now >= deadline:
                break
        # Reset so the next call re-sends the magic packet immediately instead
        # of polling silently with _wol_sent stuck at True.
        self._wol_sent = False
        await asyncio.to_thread(Utils.keep_alive)
        logger.warning(f'OpenWebUI PC did not wake up within {OWUI_WAKEUP_TIMEOUT:.0f}s')
        return False

    async def _request(self, method, path, **kwargs):
        if not await self._ensure_online():
            raise ConnectionError('OpenWebUI PC offline (wake unavailable or timed out)')
        url = f'{self.base_url.rstrip("/")}{path}'
        headers = {'Authorization': f'Bearer {self.token}'}
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.request(method, url, headers=headers, **kwargs)
            response.raise_for_status()
            if not response.content:
                return {}
            return response.json()

    @staticmethod
    def _chat_title(chat):
        if not isinstance(chat, dict):
            return ''
        for key in ('title', 'name'):
            value = chat.get(key)
            if isinstance(value, str) and value:
                return value
        inner = chat.get('chat')
        if isinstance(inner, dict):
            return inner.get('title') or inner.get('name') or ''
        return ''

    async def find_chat_by_token(self, ow_token):
        chats = await self._request('GET', OWUI_CHATS_LIST_PATH)
        if not isinstance(chats, list):
            return None
        legacy_prefix = f'[OW:{ow_token}]'
        spaced_prefix = f'{ow_token} '
        for chat in chats:
            title = self._chat_title(chat)
            if title == ow_token or title.startswith(legacy_prefix) or title.startswith(spaced_prefix):
                return chat.get('id')
        return None

    async def create_chat(self, ow_token, channel_name):
        # The title is the token alone: unique per channel, without the old
        # '[OW:token] channel' wrapper. channel_name is kept for API compatibility.
        data = await self._request('POST', '/api/v1/chats/new', json={'chat': {'title': ow_token, 'messages': []}})
        if not isinstance(data, dict):
            return None
        chat_id = data.get('id')
        if chat_id:
            try:
                folder_id = await self.ensure_folder()
                await self.set_chat_folder(chat_id, folder_id)
            except Exception as e:
                logger.warning(f'Could not file chat {chat_id} into the OpenWebUI folder: {e}')
        return chat_id

    async def ensure_folder(self, name=None):
        """Find (or create) a chat folder by name, case-insensitive; results are cached."""
        name = name or getattr(cfg.common.owui, 'folder', 'Discord')
        key = name.strip().lower()
        if key in self._folder_id_cache:
            return self._folder_id_cache[key]
        folders = await self._request('GET', '/api/v1/folders/')
        if isinstance(folders, list):
            for folder in folders:
                if isinstance(folder, dict) and str(folder.get('name', '')).strip().lower() == key:
                    self._folder_id_cache[key] = folder.get('id')
                    return folder.get('id')
        created = await self._request('POST', '/api/v1/folders/', json={'name': name})
        folder_id = created.get('id') if isinstance(created, dict) else None
        if not folder_id:
            raise RuntimeError(f'OpenWebUI folder creation failed for {name}')
        self._folder_id_cache[key] = folder_id
        return folder_id

    async def set_chat_folder(self, chat_id, folder_id):
        """Move a chat into a folder."""
        await self._request('POST', f'/api/v1/chats/{chat_id}/folder', json={'folder_id': folder_id})

    async def rename_chat(self, chat_id, title):
        await self._request('POST', f'/api/v1/chats/{chat_id}', json={'chat': {'title': title}})

    async def move_bridge_chats_to_folder(self):
        """One-shot cleanup: rename legacy '[OW:token] channel' chats to the token
        alone and file them into the bridge folder."""
        folder_id = await self.ensure_folder()
        chats = await self._request('GET', OWUI_CHATS_LIST_PATH)
        if not isinstance(chats, list):
            return 0
        moved = 0
        for chat in chats:
            if not isinstance(chat, dict):
                continue
            title = self._chat_title(chat)
            if not title.startswith('[OW:'):
                continue
            chat_id = chat.get('id')
            try:
                if ']' in title:
                    token_part = title[len('[OW:'):title.index(']')].strip()
                    if token_part:
                        await self.rename_chat(chat_id, token_part)
                await self.set_chat_folder(chat_id, folder_id)
                moved += 1
            except Exception as e:
                logger.warning(f'Bridge chat migration failed for {chat_id}: {e}')
        if moved:
            logger.info(f'Migrated {moved} bridge chat(s) into the OpenWebUI folder.')
        return moved

    @feature('owui', default='')
    async def call(self, chat_id, system_prompt='', user_content='', model=None, temperature=0.7, web_search=False, image_parts=None, tools=None):
        parent_id = None
        try:
            chat_data = await self._request('GET', f'/api/v1/chats/{chat_id}')
            history = (chat_data.get('chat') or {}).get('history') or {}
            parent_id = history.get('currentId')
        except Exception as e:
            logger.warning(f'Could not read chat {chat_id} for message chaining: {e}')

        user_msg_id = str(uuid.uuid4())
        assistant_msg_id = str(uuid.uuid4())
        # Images travel as OpenAI-style multimodal content parts (data URIs),
        # which OpenWebUI passes through to the model.
        user_content_payload = user_content
        if image_parts:
            user_content_payload = [{'type': 'text', 'text': user_content or ''}] + list(image_parts)
        messages = []
        if system_prompt:
            messages.append({'role': 'system', 'content': system_prompt})
        messages.append({'id': user_msg_id, 'role': 'user', 'content': user_content_payload, 'parentId': parent_id})
        params = {'temperature': temperature}
        payload = {
            'model': model or self.default_model,
            'chat_id': chat_id,
            'id': assistant_msg_id,
            'parent_id': parent_id,
            'user_message': {'id': user_msg_id, 'parentId': parent_id, 'role': 'user', 'content': user_content_payload},
            'messages': messages,
            'params': params,
            'stream': False,
        }
        if web_search:
            params['function_calling'] = 'legacy'
            payload['features'] = {'web_search': True}
        if tools:
            payload['tools'] = tools
        data = await self._request('POST', OWUI_COMPLETIONS_PATH, json=payload)
        if isinstance(data, dict):
            choices = data.get('choices')
            if isinstance(choices, list) and choices:
                choice = choices[0] if isinstance(choices[0], dict) else {}
                message = choice.get('message') if isinstance(choice.get('message'), dict) else {}
                return (message.get('content') or choice.get('text') or '').strip()
        return ''

    @staticmethod
    def extract_token(topic):
        header = (topic or '').partition('---')[0]
        match = re.search(OWUI_TOKEN_PATTERN, header)
        return match.group(1) if match else None

    @staticmethod
    def inject_token(topic, ow_token):
        header, separator, system_prompt = (topic or '').partition('---')
        header = header.rstrip().rstrip('|').rstrip()
        token_pair = f'OWToken: {ow_token}'
        new_header = f'{header} | {token_pair}' if header else token_pair
        return f'{new_header} {separator}{system_prompt}' if separator else new_header

    @staticmethod
    def remove_token(topic):
        header, separator, system_prompt = (topic or '').partition('---')
        kept = []
        for item in header.split('|'):
            key, colon, _ = item.partition(':')
            if colon and key.strip().lower() == 'owtoken':
                continue
            item = item.strip()
            if item:
                kept.append(item)
        new_header = ' | '.join(kept)
        if separator:
            return f'{new_header} {separator}{system_prompt}' if new_header else f'{separator}{system_prompt}'
        return new_header

    @staticmethod
    def set_topic_option(topic, key, value=''):
        header, separator, system_prompt = (topic or '').partition('---')
        parts = [item.strip() for item in header.split('|') if item.strip()]
        key_l = key.lower()
        updated = False
        for i, item in enumerate(parts):
            item_key, colon, _ = item.partition(':')
            if colon and item_key.strip().lower() == key_l:
                if value:
                    parts[i] = f'{key}: {value}'
                else:
                    parts.pop(i)
                updated = True
                break
        if not updated and value:
            parts.append(f'{key}: {value}')
        new_header = ' | '.join(parts)
        if separator:
            return f'{new_header} {separator}{system_prompt}' if new_header else f'{separator}{system_prompt}'
        return new_header

    def topic_params(self, topic):
        header, _, prompt = (topic or '').partition('---')
        settings = {}
        for item in header.split('|'):
            key, colon, value = item.partition(':')
            if colon:
                settings[key.strip().lower()] = value.strip()
        system_prompt = f'{prompt.strip()} {settings.get("soul", "")}'.strip()
        if not system_prompt:
            system_prompt = self.default_system_prompt()
        model = settings.get('model') or self.default_model
        temperature = OWUI_TEMPERATURE_DEFAULT
        if 'temperature' in header.lower():
            try:
                temperature = float(settings.get('temperature', OWUI_TEMPERATURE_FALLBACK))
            except ValueError:
                temperature = OWUI_TEMPERATURE_FALLBACK
        web_search = settings.get('websearch', '').lower() == 'true'
        tools = [
            item.strip() for item in settings.get('tools', '').split(',')
            if item.strip() and item.strip().lower() != 'none'
        ]
        return system_prompt, model, temperature, web_search, tools

    @staticmethod
    def default_system_prompt():
        agents = getattr(cfg, 'agents', None)
        return (getattr(agents, 'default', '') or OWUI_DEFAULT_SYSTEM_PROMPT).strip()

    @staticmethod
    def normalize_topic(topic):
        topic = topic or ''
        header, separator, prompt = topic.partition('---')
        parts = [item.strip() for item in header.split('|') if item.strip()]
        keys = {item.partition(':')[0].strip().lower() for item in parts if ':' in item}
        changed = False
        if 'websearch' not in keys:
            parts.append('websearch: false')
            changed = True
        if 'tools' not in keys:
            parts.append('tools: none')
            changed = True
        if not prompt.strip():
            changed = True
        if not changed:
            return topic, False
        new_header = ' | '.join(parts)
        if prompt.strip():
            new_topic = f'{new_header} {separator}{prompt}' if separator else new_header
        else:
            default_prompt = OpenWebUI.default_system_prompt()
            new_topic = f'{new_header} --- {default_prompt}' if new_header else f'--- {default_prompt}'
        return new_topic, True

    async def resolve(self, topic, channel_name):
        ow_token = self.extract_token(topic)
        chat_id = None
        if ow_token:
            try:
                chat_id = await self.find_chat_by_token(ow_token)
            except Exception as e:
                logger.error(f'OpenWebUI chat lookup failed (OW:{ow_token}): {e}')
        if chat_id:
            return chat_id, None
        token = ow_token or secrets.token_hex(6)
        chat_id = await self.create_chat(token, channel_name)
        if not chat_id:
            raise RuntimeError('invalid conversation response')
        return chat_id, (self.inject_token(topic, token) if not ow_token else None)

    async def ask(self, chat_id, topic, content, image_parts=None):
        system_prompt, model, temperature, web_search, tools = self.topic_params(topic)
        return await self.call(chat_id, system_prompt, content, model, temperature, web_search, image_parts, tools)

    async def upload_file(self, filename, data):
        payload = await self._request('POST', OWUI_FILES_PATH, files={'file': (filename, data)})
        file_id = payload.get('id') if isinstance(payload, dict) else None
        if not file_id:
            raise RuntimeError(f'OpenWebUI file upload failed for {filename}')
        return file_id

    async def list_tools(self):
        data = await self._request('GET', '/api/v1/tools/')
        if not isinstance(data, list):
            return []
        tools = []
        for item in data:
            if not isinstance(item, dict):
                continue
            tool_id = item.get('id')
            if not tool_id:
                continue
            meta = item.get('meta') if isinstance(item.get('meta'), dict) else {}
            tools.append({
                'id': tool_id,
                'name': item.get('name') or meta.get('name') or tool_id,
                'description': (meta.get('description') or '').strip(),
            })
        return tools

    async def forward_choice(self, topic, choice, channel_id=None):
        system_prompt, model, temperature, web_search, _tools = self.topic_params(topic)
        ow_token = self.extract_token(topic)
        chat_id = await self.find_chat_by_token(ow_token) if ow_token else None
        if not chat_id:
            logger.warning(f'No OpenWebUI conversation found for poll choice (channel {channel_id})')
            return
        await self.call(chat_id, system_prompt, choice, model, temperature, web_search)


owui = OpenWebUI()