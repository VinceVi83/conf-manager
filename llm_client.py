"""Client for the LLM gateway (chat + speech-to-text) with Wake-on-LAN support."""

import asyncio
import json
import logging
import re
import socket
import time
from collections.abc import Iterable
from typing import Any, Dict

import requests
import urllib3
try:
    from common.conf_manager import cfg  # type: ignore
except ImportError:
    from conf_manager import cfg  # type: ignore

logger = logging.getLogger(__name__)

# Wake-on-LAN / wakeup-wait tuning: same 180 s window as owui_client
# (a suspended-PC resume + both gateway ports answering takes ~50 s) and the
# rpi-proxy 5 s magic-packet resend — a single broadcast can be lost.
LLM_WAKEUP_TIMEOUT = 180.0
LLM_WAKEUP_POLL_INTERVAL = 2.0
LLM_WOL_RESEND_INTERVAL = 5.0


def get_llm_config(mode: str = 'instruct'):
    """Per-mode default model/options.

    Options are returned as-is and sent untouched to the gateway (no filtering,
    no translation): engine-specific keys unknown to the OpenAI-compatible
    backend are simply ignored by the proxy engines.
    """
    configs = {
        'extract': {
            'model': 'qwen2.5:3b',
            'options': {
                'num_predict': 512,
                'temperature': 0.0, 
                'top_p': 0.5, 'top_k': 10,
                'repeat_penalty': 1.0,
                'presence_penalty': 0.0,
                'frequency_penalty': 0.0,
            }
        },
        'instruct': {
            'model': 'qwen2.5:3b',
            'options': {
                'num_predict': 256,
                'temperature': 0.1,
                'top_p': 0.5,
                'top_k': 10,
                'repeat_penalty': 1.5,
                'presence_penalty': 0.5,
                'frequency_penalty': 0.5
            }
        },
        'summarize': {
            'model': 'qwen2.5:3b',
            'options': {
                'num_predict': 4096,
                'temperature': 0.1,
                'top_p': 0.5,
                'top_k': 10,
                'repeat_penalty': 1.5,
                'presence_penalty': 0.5,
                'frequency_penalty': 0.5
            }
        },
        'creative': {
            'model': 'Qwen4-35B-A3B',
            'options': {
                'num_predict': 4096,
                'temperature': 0.1,
                'top_p': 0.5,
                'top_k': 10,
                'repeat_penalty': 1.5,
                'presence_penalty': 0.5,
                'frequency_penalty': 0.5
            }
        }
    }
    cfg = configs.get(mode, configs['instruct'])
    return cfg['model'], cfg['options']


# Markdown decorations LLMs wrap around bare tokens (backticks, quotes, bold...).
_TOOL_DECORATION_CHARS = "`\"'*~ \t\r\n"


def clean_tool_name(raw: str, known_tools: Iterable[str] | None = None) -> str:
    """Bare tool-name token from an LLM answer.

    Without known_tools, strips markdown decorations from the answer. With
    known_tools, the first identifier in the text matching a known name
    (case-insensitive fallback) wins, so prose around the name is tolerated.
    """
    if not raw:
        return ""
    text = raw.strip()
    if known_tools:
        known = set(known_tools)
        lowered = {name.lower(): name for name in known}
        for token in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text):
            if token in known:
                return token
            match = lowered.get(token.lower())
            if match:
                return match
    return text.strip(_TOOL_DECORATION_CHARS)


def extract_json(raw: str) -> dict | list | None:
    """Parse JSON out of an LLM answer.

    Tolerates ```json fences and surrounding prose: tries the whole text
    first, then the first {...} block. Returns the parsed object, or None
    when nothing parseable is found.
    """
    if not raw:
        return None
    text = raw.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            pass
    return None


class LLMGatewayClient:
    """Singleton client for the LLM gateway (LLM on one port, speech-to-text on another), built from cfg, with Wake-on-LAN support."""

    _instance = None

    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self, timeout=120, fallback=None, fallback_model=None):
        if getattr(self, "_initialized", False):
            return

        self.server_ip = cfg.common.llm_gateway.server_ip
        self.llm_port = int(cfg.common.llm_gateway.port)
        self.stt_port = int(cfg.common.llm_gateway.stt_port)
        self.llm_base_url = f"http://{self.server_ip}:{self.llm_port}"
        self.stt_base_url = f"http://{self.server_ip}:{self.stt_port}"
        self.server_mac = cfg.common.llm_gateway.server_mac
        self.wakeup_port = int(cfg.common.llm_gateway.wakeup_port)
        self.activity_port = int(getattr(cfg.common.llm_gateway, "activity_port", None) or 58002)
        self.timeout = timeout
        self.fallback = fallback
        self.fallback_model = fallback_model or cfg.common.llm_gateway.default_model
        self._models_index = None
        self._wol_sent = False
        self._initialized = True

    def _tcp_check(self, port):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(2)
            return s.connect_ex((self.server_ip, port)) == 0

    def _send_wol(self):
        mac = bytes.fromhex(self.server_mac.replace(":", "").replace("-", ""))
        packet = b"\xff" * 6 + mac * 16
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            s.sendto(packet, ("255.255.255.255", self.wakeup_port))

    def _ack_wol(self, retries=3, delay=2.0):
        """Re-arm the PC inactivity monitor after a wake. Retried: the activity
        API can still be starting when the gateway ports are already up."""
        url = f"http://{self.server_ip}:{self.activity_port}/wol-ack"
        for attempt in range(1, retries + 1):
            try:
                response = requests.post(url, timeout=5)
                response.raise_for_status()
                logger.info("wol-ack sent, inactivity monitor re-armed")
                return True
            except requests.RequestException as exc:
                if attempt < retries:
                    time.sleep(delay)
                else:
                    logger.warning(
                        f"wol-ack failed after {retries} attempts (PC awake, "
                        f"inactivity monitor NOT re-armed): {exc}"
                    )
                    return False

    def _wait_for_wakeup(self, timeout=LLM_WAKEUP_TIMEOUT):
        """Poll both gateway ports, resending the magic packet every
        LLM_WOL_RESEND_INTERVAL seconds while waiting (one lost broadcast must
        not leave the PC asleep until the next _ensure_online call)."""
        deadline = time.monotonic() + timeout
        last_wol = time.monotonic()
        while True:
            if self._tcp_check(self.llm_port) and self._tcp_check(self.stt_port):
                return True
            now = time.monotonic()
            if now >= deadline:
                return False
            if now - last_wol >= LLM_WOL_RESEND_INTERVAL:
                self._send_wol()
                last_wol = now
            time.sleep(LLM_WAKEUP_POLL_INTERVAL)

    def _ensure_online(self):
        if self._tcp_check(self.llm_port) and self._tcp_check(self.stt_port):
            self._wol_sent = False
            return True
        if not self._wol_sent:
            self._send_wol()
            self._wol_sent = True
        if not self._wait_for_wakeup():
            # Reset so the next call re-sends the magic packet immediately
            # instead of polling silently with _wol_sent stuck at True.
            self._wol_sent = False
            return False
        self._wol_sent = False
        self._ack_wol()
        return True

    def _model_index(self):
        if self._models_index is None:
            result = self.list()
            models = result.get("content") if isinstance(result, dict) else None
            if not isinstance(models, list):
                return {}
            index = {}
            for model_id in models:
                index.setdefault(model_id, model_id)
                if "/" in model_id:
                    index.setdefault(model_id.split("/", 1)[1], model_id)
            self._models_index = index
        return self._models_index

    def _post_json(self, base_url, path, payload, timeout):
        response = requests.post(f"{base_url}{path}", json=payload, timeout=timeout)
        response.raise_for_status()
        return response.json()

    def _chat(self, system_prompt, user_prompt, model, options, timeout):
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if options:
            payload.update(options)
        data = self._post_json(self.llm_base_url, "/v1/chat/completions", payload, timeout)
        return data["choices"][0]["message"]["content"]

    def _transcribe(self, audio_bytes, filename, language, timeout):
        response = requests.post(
            f"{self.stt_base_url}/v1/audio/transcriptions",
            files={"file": (filename, audio_bytes)},
            data={"model": "whisper-1", "language": language},
            timeout=timeout,
        )
        response.raise_for_status()
        return response.json()["text"]

    def _download(self, audio_source):
        if audio_source.startswith(("http://", "https://")):
            try:
                response = requests.get(audio_source, timeout=60)
            except requests.exceptions.SSLError:
                # Local gateways serve a self-signed cert (cert.pem/key.pem):
                # retry without verification, same convention as conf_manager.
                urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
                logger.warning(f"TLS verification failed for {audio_source}, retrying without cert verification")
                response = requests.get(audio_source, timeout=60, verify=False)
            response.raise_for_status()
            return response.content
        with open(audio_source, "rb") as file:
            return file.read()

    def _run(self, func, *args, **kwargs):
        try:
            if not self._ensure_online():
                return self._fallback_or_error(*args, **kwargs)
            return {"content": func(*args, **kwargs)}
        except Exception as e:
            logger.exception("Gateway call failed")
            return {"content": str(e), "error": str(e)}

    def _fallback_or_error(self, *args, **kwargs):
        if self.fallback:
            return {"content": self.fallback(*args, **kwargs)}
        return {"content": "gateway offline", "error": "gateway offline"}

    def call(self, system_prompt, user_prompt, model=None, options=None, mode="instruct", timeout=120):
        """Chat completion.

        Model resolution goes through the cached gateway model index (dynamic
        dictionary from /v1/models mapping bare names to engine-prefixed route
        ids): an explicit ``model`` wins — bare names like 'qwen2.5:3b' resolve
        to 'ollama/qwen2.5:3b' when the gateway exposes them, unknown names are
        sent as-is; otherwise the mode default model from get_llm_config(mode)
        is resolved, falling back to cfg fallback_model.

        Options: caller-provided options are sent as-is (no filtering, no
        translation); when None, the mode default options are sent as-is.

        Result contract: {"content": ...} on success,
        {"content": ..., "error": ...} on failure.
        """
        default_model, default_options = get_llm_config(mode)
        if model:
            model = self._model_index().get(model, model)
        else:
            model = self._model_index().get(default_model, self.fallback_model)
        result = self._run(self._chat, system_prompt, user_prompt, model, options or default_options, timeout)
        if "error" in result and "404" in str(result["error"]):
            # The gateway rejected the model route: the cached index is likely
            # stale (engine-prefixed route id appeared after the last /v1/models
            # call). Refresh the index and retry once with the resolved route.
            logger.warning(f"Model '{model}' unknown to gateway (404), refreshing model index and retrying")
            self._models_index = None
            resolved = self._model_index().get(model, model)
            if resolved != model:
                result = self._run(self._chat, system_prompt, user_prompt, resolved, options or default_options, timeout)
        return result

    def transcribe(self, audio_url, language="fr", timeout=300):
        return self._run(lambda: self._transcribe(self._download(audio_url), "audio.ogg", language, timeout))

    def transcribe_and_call(self, audio_url, system_prompt="", model=None, options=None, mode="instruct", language="fr", timeout=120):
        transcription = self.transcribe(audio_url, language)
        if "error" in transcription:
            return transcription
        return self.call(system_prompt, transcription["content"], model, options, mode, timeout)

    def list(self):
        return self._run(lambda: [m["id"] for m in requests.get(f"{self.llm_base_url}/v1/models", timeout=30).json()["data"]])

    async def acall(self, *args, **kwargs):
        return await asyncio.to_thread(self.call, *args, **kwargs)

    async def atranscribe(self, *args, **kwargs):
        return await asyncio.to_thread(self.transcribe, *args, **kwargs)

    async def atranscribe_and_call(self, *args, **kwargs):
        return await asyncio.to_thread(self.transcribe_and_call, *args, **kwargs)

    async def alist(self):
        return await asyncio.to_thread(self.list)


def pick_model(client):
    result = client.list()
    return result["content"][0] if "content" in result else None

llm = LLMGatewayClient()