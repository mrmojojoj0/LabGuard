import json
from types import SimpleNamespace
from urllib.error import URLError

import pytest
from labguard_server import llm


class _Response:
    def __init__(self, body):
        self.body = json.dumps(body).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _size=-1):
        return self.body


def test_gemini_uses_native_generate_content(monkeypatch):
    seen = {}

    def fake_urlopen(request, timeout):
        seen["request"] = request
        seen["timeout"] = timeout
        return _Response({"candidates": [{"content": {"parts": [{"text": '{"kind":"MANUAL"}'}]}}]})

    monkeypatch.setattr(llm, "urlopen", fake_urlopen)
    settings = SimpleNamespace(llm_base_url="https://generativelanguage.googleapis.com/v1beta",
        llm_model="gemini-flash-latest", llm_api_key="test-key", llm_timeout_seconds=30)

    result = llm.chat_json(settings, system="safe system", user="visible page")

    request = seen["request"]
    assert request.full_url.endswith("/v1beta/models/gemini-flash-latest:generateContent")
    assert request.get_header("X-goog-api-key") == "test-key"
    assert request.get_header("Authorization") is None
    body = json.loads(request.data)
    assert body["systemInstruction"]["parts"][0]["text"] == "safe system"
    assert body["contents"][0]["parts"][0]["text"] == "visible page"
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert result == {"kind": "MANUAL"}


def test_local_ollama_uses_native_chat_and_disables_thinking(monkeypatch):
    seen = {}

    def fake_urlopen(request, timeout):
        seen["request"] = request
        seen["timeout"] = timeout
        return _Response({"message": {"role": "assistant", "content": '{"kind":"MANUAL"}'}})

    monkeypatch.setattr(llm, "urlopen", fake_urlopen)
    settings = SimpleNamespace(llm_base_url="http://localhost:11434/api/chat",
        llm_model="qwen3.5:0.8b", llm_api_key=None, llm_timeout_seconds=30)

    result = llm.chat_json(settings, system="safe system", user="visible page")

    request = seen["request"]
    assert request.full_url == "http://localhost:11434/api/chat"
    body = json.loads(request.data)
    assert body["stream"] is False
    assert body["think"] is False
    assert body["format"] == "json"
    assert result == {"kind": "MANUAL"}


def test_logs_request_before_provider_connection_failure(monkeypatch, capsys):
    def fail_urlopen(_request, timeout):
        raise URLError("provider unavailable")

    monkeypatch.setattr(llm, "urlopen", fail_urlopen)
    settings = SimpleNamespace(llm_base_url="http://localhost:11434",
        llm_model="qwen3.5:0.8b", llm_api_key=None, llm_timeout_seconds=30)

    with pytest.raises(llm.LLMUnavailable, match="llm_provider_connection_failed"):
        llm.chat_json(settings, system="safe system", user="visible page")

    output = capsys.readouterr().out
    assert "LLM request starting (localhost, model=qwen3.5:0.8b)" in output
    assert "visible page" not in output


def test_openai_compatible_endpoints_keep_chat_completions(monkeypatch):
    seen = {}

    def fake_urlopen(request, timeout):
        seen["request"] = request
        return _Response({"choices": [{"message": {"content": '{"operation":"INSTALL"}'}}]})

    monkeypatch.setattr(llm, "urlopen", fake_urlopen)
    settings = SimpleNamespace(llm_base_url="http://127.0.0.1:1234/v1", llm_model="local-model",
        llm_api_key=None, llm_timeout_seconds=30)

    result = llm.chat_json(settings, system="system", user="user")

    request = seen["request"]
    assert request.full_url == "http://127.0.0.1:1234/v1/chat/completions"
    assert json.loads(request.data)["response_format"] == {"type": "json_object"}
    assert result == {"operation": "INSTALL"}
