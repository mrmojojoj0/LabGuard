"""Small server-only client for local or remote OpenAI-compatible endpoints."""
from __future__ import annotations

import json
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen


class LLMUnavailable(RuntimeError):
    pass


MAX_RESPONSE_BYTES = 32 * 1024


def chat_json(settings, *, system: str, user: str, model: str | None = None) -> dict:
    selected_model = model or settings.llm_model
    if not settings.llm_base_url or not selected_model:
        raise LLMUnavailable("llm_not_configured")
    if (not isinstance(selected_model, str) or len(selected_model.strip()) > 128
            or not selected_model.strip() or any(ord(char) < 32 for char in selected_model)):
        raise LLMUnavailable("llm_model_invalid")
    selected_model = selected_model.strip()
    base = settings.llm_base_url.rstrip("/")
    parsed_base = urlsplit(base)
    is_gemini = (parsed_base.hostname or "").casefold() == "generativelanguage.googleapis.com"
    is_ollama = ((parsed_base.hostname or "").casefold() in {"localhost", "127.0.0.1", "::1"}
                  and parsed_base.port == 11434)
    # Gemini exposes both its native generateContent API and an
    # OpenAI-compatible /v1beta/openai/ endpoint. Select by configured path,
    # not hostname alone, so the compatible endpoint gets the right URL,
    # body format, and Bearer authentication.
    is_gemini_openai_compat = is_gemini and "openai" in parsed_base.path.casefold().split("/")
    is_gemini_native = is_gemini and not is_gemini_openai_compat
    if is_ollama:
        endpoint = f"{parsed_base.scheme}://{parsed_base.netloc}/api/chat"
        request_body = {
            "model": selected_model,
            "stream": False,
            "think": False,
            "format": "json",
            "max_tokens": 50,
            "options": {"temperature": 0, "num_predict": 4000},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
    elif is_gemini_native:
        if base.endswith(":generateContent"):
            endpoint = base
        elif base.endswith("/models"):
            endpoint = f"{base}/{quote(selected_model, safe='')}:generateContent"
        else:
            endpoint = f"{base}/models/{quote(selected_model, safe='')}:generateContent"
        request_body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json"},
        }
    else:
        endpoint = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
        request_body = {
                 "model": selected_model,
                 "temperature": 0,
                 "max_tokens": 4000,
                 "response_format": {"type": "json_object"},
                 "messages": [
                     {"role": "system", "content": system},
                     {"role": "user", "content": user},
                 ],
            }
    body = json.dumps(request_body, separators=(",", ":")).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if settings.llm_api_key:
        if is_gemini_native:
            headers["x-goog-api-key"] = settings.llm_api_key
        else:
            headers["Authorization"] = f"Bearer {settings.llm_api_key}"
    request = Request(endpoint, data=body, headers=headers, method="POST")
    print(f"LLM request starting ({parsed_base.hostname or 'unknown'}, model={selected_model})",
        flush=True)
    try:
        with urlopen(request, timeout=settings.llm_timeout_seconds) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except HTTPError as exc:
        # Keep provider credentials and response bodies out of API errors/logs,
        # but preserve the upstream status so configuration problems can be
        # distinguished from quotas and temporary provider failures.
        raise LLMUnavailable(f"llm_provider_http_{exc.code}") from exc
    except TimeoutError as exc:
        raise LLMUnavailable("llm_provider_timeout") from exc
    except (URLError, OSError) as exc:
        raise LLMUnavailable("llm_provider_connection_failed") from exc
    if len(raw) > MAX_RESPONSE_BYTES:
        raise LLMUnavailable("llm_response_too_large")
    try:
        envelope = json.loads(raw)
        print(f"LLM envelope ({selected_model}): {envelope}", flush=True)
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise LLMUnavailable("llm_invalid_response_envelope") from exc
    try:
        if is_ollama:
            content = envelope["message"]["content"]
        elif is_gemini_native:
            parts = envelope["candidates"][0]["content"]["parts"]
            content = "".join(part["text"] for part in parts
                if isinstance(part, dict) and isinstance(part.get("text"), str))
        else:
            content = envelope["choices"][0]["message"]["content"]
            if isinstance(content, list):
                content = "".join(part.get("text", "") for part in content
                    if isinstance(part, dict) and isinstance(part.get("text"), str))
        if not isinstance(content, str) or not content.strip() or len(content) > MAX_RESPONSE_BYTES:
            raise ValueError("invalid content")
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise LLMUnavailable("llm_invalid_response_shape") from exc

    candidate = content.strip()
    if candidate.startswith("```"):
        candidate = candidate.removeprefix("```").removeprefix("json").strip()
        if candidate.endswith("```"):
            candidate = candidate[:-3].strip()
    print(f"LLM response ({selected_model}): {candidate[:MAX_RESPONSE_BYTES]}", flush=True)
    try:
        result = json.loads(candidate)
    except json.JSONDecodeError:
        # Be tolerant of a short preamble while still requiring one JSON object.
        start = candidate.find("{")
        if start < 0:
            raise LLMUnavailable("llm_non_json_content")
        try:
            result, _end = json.JSONDecoder().raw_decode(candidate[start:])
        except json.JSONDecodeError as exc:
            raise LLMUnavailable("llm_non_json_content") from exc
    if not isinstance(result, dict):
        raise LLMUnavailable("llm_non_json_content")
    return result
