"""Stdlib LLM HTTP client supporting OpenAI-compatible, Gemini, and Anthropic."""

from __future__ import annotations

import json
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from loka.core.http import RequestCancelledError, cancellable_urlopen

# provider -> (wire_format, default_base_url, api_key_env_var, default_model)
PROVIDER_PRESETS: dict[str, tuple[str, str, str, str]] = {
    "openai": ("openai_compat", "https://api.openai.com/v1", "OPENAI_API_KEY", "gpt-4o-mini"),
    "openrouter": (
        "openai_compat",
        "https://openrouter.ai/api/v1",
        "OPENROUTER_API_KEY",
        "google/gemini-2.5-flash",
    ),
    "ollama": ("openai_compat", "http://localhost:11434/v1", "", "qwen2.5:14b"),
    "lmstudio": ("openai_compat", "http://localhost:1234/v1", "", "local-model"),
    "openai_compat": ("openai_compat", "http://localhost:11434/v1", "OPENAI_API_KEY", "gpt-4o-mini"),
    "gemini": (
        "gemini",
        "https://generativelanguage.googleapis.com/v1beta",
        "GEMINI_API_KEY",
        "gemini-2.5-flash",
    ),
    "anthropic": (
        "anthropic",
        "https://api.anthropic.com/v1",
        "ANTHROPIC_API_KEY",
        "claude-3-5-haiku-latest",
    ),
}

_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.S | re.I)
_REASONING_BLOCK_RE = re.compile(
    r"<(?:think|thought)>.*?</(?:think|thought)>|<\|thought\|>.*?<\|thought\|>",
    re.S | re.I,
)
_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
_TRAILING_COMMA_RE = re.compile(r",(\s*[}\]])")
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")

HttpTransportFn = Callable[[str, dict[str, str], dict[str, Any], int], dict[str, Any]]


@dataclass(slots=True)
class LlmConfig:
    provider: str = "openai"
    model: str = ""
    api_key: str = ""
    base_url: str = ""
    temperature: float = 0.2
    timeout: int = 90
    extra_headers: dict[str, str] = field(default_factory=dict)

    def resolved(self) -> tuple[str, str, str, str]:
        """Return `(wire_format, base_url, api_key, model)` with preset defaults applied."""
        preset = PROVIDER_PRESETS.get(self.provider)
        if preset is None:
            valid = ", ".join(sorted(PROVIDER_PRESETS))
            raise ValueError(f"Unknown LLM provider '{self.provider}'. Expected one of: {valid}")
        wire_format, default_url, env_var, default_model = preset
        base_url = (self.base_url or default_url).rstrip("/")
        api_key = self.api_key or (os.environ.get(env_var, "") if env_var else "")
        model = self.model or default_model
        return wire_format, base_url, api_key, model


def _is_local_url(url: str) -> bool:
    host = urllib.parse.urlparse(url).hostname or ""
    return host in {"localhost", "127.0.0.1", "::1"}


def _default_http_transport_cancellable(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: int,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    req_headers = dict(headers)
    req_headers.setdefault("User-Agent", _DEFAULT_USER_AGENT)
    req_headers.setdefault("Accept", "application/json")
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=req_headers, method="POST")
    try:
        raw = cancellable_urlopen(req, timeout=timeout, cancel_event=cancel_event)
        return json.loads(raw.decode("utf-8"))
    except RequestCancelledError:
        raise
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"LLM HTTP {exc.code} ({url}): {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"LLM connection error ({url}): {exc.reason}") from exc


def _default_http_transport(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: int,
) -> dict[str, Any]:
    return _default_http_transport_cancellable(url, headers, payload, timeout, None)


def _repair_json_escapes(text: str) -> str:
    """Repair invalid backslash escapes inside JSON strings without altering valid ones."""
    out: list[str] = []
    in_string = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if not in_string:
            if ch == '"':
                in_string = True
            out.append(ch)
            i += 1
            continue
        if ch == '"':
            in_string = False
            out.append(ch)
            i += 1
            continue
        if ch == "\\":
            if i + 1 >= n:
                out.append("\\\\")
                i += 1
                continue
            nxt = text[i + 1]
            if nxt in '"\\/bfnrt':
                out.append("\\" + nxt)
                i += 2
                continue
            if nxt == "u" and i + 6 <= n and all(c in _HEX_DIGITS for c in text[i + 2 : i + 6]):
                out.append(text[i : i + 6])
                i += 6
                continue
            if nxt == "'":
                out.append("'")
                i += 2
                continue
            out.append("\\\\" + nxt)
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _try_parse_json(snippet: str) -> Any:
    try:
        return json.loads(snippet)
    except json.JSONDecodeError as orig_exc:
        repaired = _repair_json_escapes(snippet)
        try:
            return json.loads(repaired, strict=False)
        except json.JSONDecodeError:
            no_trailing = _TRAILING_COMMA_RE.sub(r"\1", repaired)
            try:
                return json.loads(no_trailing, strict=False)
            except json.JSONDecodeError:
                raise orig_exc


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Parse a JSON object (or wrap a top-level list as `{'edits': [...]}`) from model output."""
    text = _REASONING_BLOCK_RE.sub("", raw_text).strip()
    fence_match = _CODE_FENCE_RE.match(text)
    if fence_match:
        text = fence_match.group(1).strip()

    parsed: Any = None
    try:
        parsed = _try_parse_json(text)
    except json.JSONDecodeError:
        obj_start, obj_end = text.find("{"), text.rfind("}")
        arr_start, arr_end = text.find("["), text.rfind("]")
        candidates: list[str] = []
        if arr_start != -1 and arr_end > arr_start and (obj_start == -1 or arr_start < obj_start):
            candidates.append(text[arr_start : arr_end + 1])
        if obj_start != -1 and obj_end > obj_start:
            candidates.append(text[obj_start : obj_end + 1])
        if arr_start != -1 and arr_end > arr_start and text[arr_start : arr_end + 1] not in candidates:
            candidates.append(text[arr_start : arr_end + 1])

        last_err: Exception | None = None
        for snippet in candidates:
            try:
                parsed = _try_parse_json(snippet)
                break
            except json.JSONDecodeError as exc:
                last_err = exc
        if parsed is None:
            detail = f" ({last_err})" if last_err else ""
            raise ValueError(f"Model response did not contain valid JSON{detail}: {text[:200]}")

    if isinstance(parsed, list):
        return {"edits": parsed}
    if not isinstance(parsed, dict):
        raise ValueError(f"Expected JSON object from LLM, got {type(parsed).__name__}")
    return parsed


class LlmClient:
    """Thin client wrapping OpenAI-compatible, Gemini, and Anthropic JSON completions."""

    def __init__(
        self,
        config: LlmConfig,
        *,
        http_transport: HttpTransportFn | None = None,
    ) -> None:
        self.config = config
        self._transport = http_transport or _default_http_transport

    def _send(
        self,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        timeout: int,
        cancel_event: threading.Event | None,
    ) -> dict[str, Any]:
        if self._transport is _default_http_transport:
            return _default_http_transport_cancellable(url, headers, payload, timeout, cancel_event)
        return self._transport(url, headers, payload, timeout)

    def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        wire_format, base_url, api_key, model = self.config.resolved()
        needs_key = self.config.provider in {"openai", "openrouter", "gemini", "anthropic"}
        if needs_key and not api_key:
            env_var = PROVIDER_PRESETS[self.config.provider][2]
            raise ValueError(
                f"Missing API key for provider '{self.config.provider}'. "
                f"Pass --api-key or set environment variable {env_var}."
            )

        if wire_format == "openai_compat":
            url = f"{base_url}/chat/completions"
            headers = {"Content-Type": "application/json"}
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            headers.update(self.config.extra_headers)
            payload: dict[str, Any] = {
                "model": model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": self.config.temperature,
            }
            if self.config.provider in {"openai", "openrouter"}:
                payload["response_format"] = {"type": "json_object"}
            resp = self._send(url, headers, payload, self.config.timeout, cancel_event)
            msg = resp["choices"][0]["message"]
            content = msg.get("content")
            if not isinstance(content, str) or not content.strip():
                has_reasoning = bool(msg.get("reasoning_content") or msg.get("reasoning"))
                hint = " (model returned reasoning_content without final content)" if has_reasoning else ""
                raise ValueError(f"LLM returned empty content{hint}")
            return extract_json_object(content)

        if wire_format == "gemini":
            encoded_model = urllib.parse.quote(model, safe="-_.")
            url = f"{base_url}/models/{encoded_model}:generateContent?key={urllib.parse.quote(api_key, safe='')}"
            headers = {"Content-Type": "application/json"}
            headers.update(self.config.extra_headers)
            payload = {
                "systemInstruction": {"parts": [{"text": system_prompt}]},
                "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                "generationConfig": {
                    "temperature": self.config.temperature,
                    "responseMimeType": "application/json",
                },
            }
            resp = self._send(url, headers, payload, self.config.timeout, cancel_event)
            parts = resp["candidates"][0]["content"]["parts"]
            text = "".join(str(p.get("text", "")) for p in parts)
            return extract_json_object(text)

        if wire_format == "anthropic":
            url = f"{base_url}/messages"
            headers = {
                "Content-Type": "application/json",
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
            }
            headers.update(self.config.extra_headers)
            payload = {
                "model": model,
                "max_tokens": 4096,
                "temperature": self.config.temperature,
                "system": system_prompt,
                "messages": [{"role": "user", "content": user_prompt}],
            }
            resp = self._send(url, headers, payload, self.config.timeout, cancel_event)
            blocks = resp.get("content", [])
            text = "".join(
                str(b.get("text", "")) for b in blocks if isinstance(b, dict) and b.get("type", "text") == "text"
            )
            return extract_json_object(text)

        raise ValueError(f"Unsupported wire format: {wire_format}")
