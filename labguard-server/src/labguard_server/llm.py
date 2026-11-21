"""Small server-only client for local or remote OpenAI-compatible endpoints."""
from __future__ import annotations

import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class LLMUnavailable(RuntimeError):
    pass


MAX_RESPONSE_BYTES = 32 * 1024


def chat_json(settings, *, system: str, user: str) -> dict:
    if not settings.llm_base_url or not settings.llm_model:
        raise LLMUnavailable("llm_not_configured")
    base = settings.llm_base_url.rstrip("/")
    endpoint = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
    body = json.dumps({
        "model": settings.llm_model,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }, separators=(",", ":")).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if settings.llm_api_key:
        headers["Authorization"] = f"Bearer {settings.llm_api_key}"
    request = Request(endpoint, data=body, headers=headers, method="POST")
    try:
        with urlopen(request, timeout=settings.llm_timeout_seconds) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        raise LLMUnavailable("llm_request_failed") from exc
    if len(raw) > MAX_RESPONSE_BYTES:
        raise LLMUnavailable("llm_response_too_large")
    try:
        envelope = json.loads(raw)
        content = envelope["choices"][0]["message"]["content"]
        if not isinstance(content, str) or len(content) > MAX_RESPONSE_BYTES:
            raise ValueError("invalid content")
        result = json.loads(content)
        if not isinstance(result, dict):
            raise ValueError("expected object")
        return result
    except (ValueError, KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
        raise LLMUnavailable("llm_invalid_response") from exc
