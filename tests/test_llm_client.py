"""llm_client tests: offline contract checks plus live integration against the running LLM and Whisper proxies."""

import asyncio
import socket
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pytest
import requests

from common.llm_client import extract_json, get_llm_config, llm, pick_model

CFG_GATEWAY_MODELS = ["ollama/qwen2.5:3b", "basalt/some-model"]
# Shared audio fixture living inside the submodule (common/sample.wav).
CFG_SAMPLE_PATH = str(Path(__file__).resolve().parents[1] / "sample.wav")

BAR_OPTIONS = {"title": "client"}


@pytest.fixture
def gw(monkeypatch):
    captured = {}

    def fake_post(base_url, path, payload, timeout):
        captured["path"] = path
        captured["payload"] = payload
        return {"choices": [{"message": {"content": "ok"}}]}

    monkeypatch.setattr(llm, "_ensure_online", lambda: True)
    monkeypatch.setattr(llm, "list", lambda: {"content": list(CFG_GATEWAY_MODELS)})
    monkeypatch.setattr(llm, "_post_json", fake_post)
    monkeypatch.setattr(llm, "_models_index", None)
    return SimpleNamespace(captured=captured)


def test_extract_mode_defaults_sent_as_is(gw):
    result = llm.call("s", "u", mode="extract")
    assert result == {"content": "ok"}
    payload = gw.captured["payload"]
    assert gw.captured["path"] == "/v1/chat/completions"
    # bare model name resolved to the engine-prefixed route id
    assert payload["model"] == "ollama/qwen2.5:3b"
    assert payload["messages"] == [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u"},
    ]
    # mode defaults sent as-is, no filtering/translation
    assert payload["num_predict"] == 512
    assert payload["temperature"] == 0.0
    assert payload["top_k"] == 10


def test_explicit_model_wins_over_mode_default(gw):
    llm.call("s", "u", model="explicit/model", mode="extract")
    assert gw.captured["payload"]["model"] == "explicit/model"


def test_explicit_bare_model_resolved_via_index(gw):
    llm.call("s", "u", model="qwen2.5:3b")
    assert gw.captured["payload"]["model"] == "ollama/qwen2.5:3b"


def test_unknown_bare_model_sent_as_is(gw):
    llm.call("s", "u", model="ghost:9b")
    assert gw.captured["payload"]["model"] == "ghost:9b"


def test_mode_model_absent_from_gateway_falls_back_to_cfg(gw):
    llm.call("s", "u", mode="creative")  # Qwen4-35B-A3B not in CFG_GATEWAY_MODELS
    assert gw.captured["payload"]["model"] == llm.fallback_model


def test_caller_options_replace_mode_defaults(gw):
    llm.call("s", "u", model="m", options={"temperature": 0})
    payload = gw.captured["payload"]
    assert payload["temperature"] == 0
    assert "num_predict" not in payload


def test_get_llm_config_mode_defaults():
    model, options = get_llm_config("extract")
    assert model == "qwen2.5:3b"
    assert options == {
        "num_predict": 512,
        "temperature": 0.0,
        "top_p": 0.5,
        "top_k": 10,
        "repeat_penalty": 1.0,
        "presence_penalty": 0.0,
        "frequency_penalty": 0.0,
    }
    assert get_llm_config("unknown-mode") == get_llm_config("instruct")


@pytest.mark.parametrize("raw,expected", [
    ('{"tool": "x"}', {"tool": "x"}),
    ('```json\n{"tool": "x"}\n```', {"tool": "x"}),
    ('```\n{"tool": "x"}\n```', {"tool": "x"}),
    ('Sure, here is the decision:\n{"tool": "x", "args": {"n": 3}}\nHope that helps!', {"tool": "x", "args": {"n": 3}}),
    ("not json at all", None),
    ("", None),
])
def test_extract_json_tolerates_fences_and_prose(raw, expected):
    assert extract_json(raw) == expected


def test_error_contract_has_content_and_error(gw, monkeypatch):
    def boom(base_url, path, payload, timeout):
        raise requests.HTTPError("404 Client Error: not found")

    monkeypatch.setattr(llm, "_post_json", boom)
    result = llm.call("s", "u", model="m")
    assert "content" in result and "error" in result
    assert result["content"] == result["error"]


def test_gateway_offline_contract(monkeypatch):
    monkeypatch.setattr(llm, "_ensure_online", lambda: False)
    result = llm.call("s", "u", model="m")
    assert result == {"content": "gateway offline", "error": "gateway offline"}


def test_model_index_maps_bare_names_to_routes(monkeypatch):
    monkeypatch.setattr(llm, "list", lambda: {"content": list(CFG_GATEWAY_MODELS)})
    monkeypatch.setattr(llm, "_models_index", None)
    index = llm._model_index()
    assert index["qwen2.5:3b"] == "ollama/qwen2.5:3b"
    assert index["ollama/qwen2.5:3b"] == "ollama/qwen2.5:3b"


def test_failed_model_listing_is_not_cached(monkeypatch):
    monkeypatch.setattr(llm, "list", lambda: {"content": "boom", "error": "boom"})
    monkeypatch.setattr(llm, "_models_index", None)
    assert llm._model_index() == {}
    assert llm._models_index is None


def reachable(ip, port):
    with socket.socket() as s:
        s.settimeout(2)
        return s.connect_ex((ip, port)) == 0


# Live integration: fail (never skip) when a service is down — activate it, then re-run.
@pytest.fixture(scope="session")
def model():
    if not reachable(llm.server_ip, llm.llm_port):
        pytest.fail(f"llm_proxy not reachable on {llm.server_ip}:{llm.llm_port}")
    if not reachable(llm.server_ip, llm.stt_port):
        pytest.fail(f"whisper_proxy not reachable on {llm.server_ip}:{llm.stt_port}")
    return pick_model(llm)


def test_models_listing_has_engine_prefixed_ids(model):
    result = llm.list()
    assert "content" in result, result
    models = result["content"]
    assert models, "proxy listed no model"
    assert all("/" in mid for mid in models)
    assert model in models


def test_chat_short_answer_is_deterministic(model):
    result = llm.call("You are a calculator.", "What is 17 + 25? Answer with the number only.", model=model, options={"temperature": 0})
    assert "content" in result, result
    assert "42" in result["content"]


def test_transcription_matches_known_sample(model):
    result = llm.transcribe(CFG_SAMPLE_PATH)
    assert "content" in result, result
    content = result["content"].lower()
    assert "bonjour" in content
    assert "whisper" in content


def test_unknown_model_returns_wrapped_404(model):
    result = llm.call("You are helpful.", "hello", model="nope/nope")
    assert "error" in result, result
    assert "404" in result["error"]


def test_missing_audio_file_returns_wrapped_error(model):
    result = llm.transcribe(str(Path(CFG_SAMPLE_PATH).with_name("absent.wav")))
    assert "error" in result, result
    assert "absent.wav" in result["error"]


def test_async_list_matches_sync(model):
    assert asyncio.run(llm.alist()) == llm.list()


def test_low_level_smoke_checks(model):
    assert llm._tcp_check(llm.llm_port)
    assert llm._tcp_check(llm.stt_port)
    assert llm._download(CFG_SAMPLE_PATH)
    assert llm._chat("You are helpful.", "Say hello in one word.", model, None, 60)
    assert llm._transcribe(llm._download(CFG_SAMPLE_PATH), "audio.ogg", "fr", 300)


def test_high_level_smoke_checks(model):
    result = llm.list()
    assert "content" in result, result
    assert result["content"]
    result = llm.call("You are helpful.", "Say hello in one word.", model=model)
    assert "content" in result, result
    result = llm.transcribe(CFG_SAMPLE_PATH)
    assert "content" in result, result
    result = llm.transcribe_and_call(CFG_SAMPLE_PATH, "Summarize in one sentence.", model=model)
    assert "content" in result, result


def test_async_smoke_checks(model):
    async def run():
        assert "content" in await llm.alist()
        assert "content" in await llm.acall("You are helpful.", "Say hello in one word.", model=model)
        assert "content" in await llm.atranscribe(CFG_SAMPLE_PATH)
        assert "content" in await llm.atranscribe_and_call(CFG_SAMPLE_PATH, "Summarize in one sentence.", model=model)

    asyncio.run(run())


if __name__ == "__main__":
    sys.exit(pytest.main([__file__]))