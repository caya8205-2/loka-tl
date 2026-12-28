"""Stdlib LLM HTTP client supporting OpenAI-compatible, Gemini, and Anthropic."""

from __future__ import annotations

import base64
import json
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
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
_DATA_IMAGE_URL_RE = re.compile(r"data:image/[a-zA-Z0-9.+-]+;base64,([A-Za-z0-9+/=\s]+)")

HttpTransportFn = Callable[[str, dict[str, str], dict[str, Any], int], dict[str, Any]]
RawTransportFn = Callable[[str, dict[str, str], bytes, int], dict[str, Any]]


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


def _default_raw_post_cancellable(
    url: str,
    headers: dict[str, str],
    body: bytes,
    timeout: int,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    req_headers = dict(headers)
    req_headers.setdefault("User-Agent", _DEFAULT_USER_AGENT)
    req_headers.setdefault("Accept", "application/json")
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


def _multipart_form_data(
    fields: dict[str, str],
    files: list[tuple[str, str, str, bytes]],
) -> tuple[bytes, str]:
    """Encode multipart/form-data body using stdlib only; returns `(body, content_type)`."""
    boundary = f"----loka-{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for key, val in fields.items():
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode("utf-8"))
        chunks.append(str(val).encode("utf-8"))
        chunks.append(b"\r\n")
    for field_name, filename, content_type, data in files:
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(
            f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n".encode("utf-8")
        )
        chunks.append(data)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _extract_image_bytes_from_data_url(url_or_b64: str) -> bytes | None:
    text = (url_or_b64 or "").strip()
    if not text:
        return None
    m = _DATA_IMAGE_URL_RE.search(text)
    if m:
        payload = re.sub(r"\s+", "", m.group(1))
        return base64.b64decode(payload)
    if text.startswith(("http://", "https://")):
        return None
    cleaned = re.sub(r"\s+", "", text)
    if len(cleaned) < 64:
        return None
    try:
        return base64.b64decode(cleaned, validate=True)
    except (ValueError, base64.binascii.Error):
        return None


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
        raw_transport: RawTransportFn | None = None,
    ) -> None:
        self.config = config
        self._transport = http_transport or _default_http_transport
        self._raw_transport = raw_transport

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

    def _send_raw(
        self,
        url: str,
        headers: dict[str, str],
        body: bytes,
        timeout: int,
        cancel_event: threading.Event | None,
    ) -> dict[str, Any]:
        if self._raw_transport is not None:
            return self._raw_transport(url, headers, body, timeout)
        return _default_raw_post_cancellable(url, headers, body, timeout, cancel_event)

    def _download_bytes(self, url: str, timeout: int, cancel_event: threading.Event | None) -> bytes:
        req = urllib.request.Request(url, headers={"User-Agent": _DEFAULT_USER_AGENT}, method="GET")
        return cancellable_urlopen(req, timeout=timeout, cancel_event=cancel_event)

    def _resolve_checked(self) -> tuple[str, str, str, str]:
        wire_format, base_url, api_key, model = self.config.resolved()
        needs_key = self.config.provider in {"openai", "openrouter", "gemini", "anthropic"}
        if needs_key and not api_key:
            env_var = PROVIDER_PRESETS[self.config.provider][2]
            raise ValueError(
                f"Missing API key for provider '{self.config.provider}'. "
                f"Pass --api-key or set environment variable {env_var}."
            )
        return wire_format, base_url, api_key, model

    def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        wire_format, base_url, api_key, model = self._resolve_checked()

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

    def complete_json_with_image(
        self,
        system_prompt: str,
        user_prompt: str,
        image_bytes: bytes,
        mime_type: str = "image/png",
        *,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Send an image + text prompt and parse a JSON object response."""
        wire_format, base_url, api_key, model = self._resolve_checked()
        b64 = base64.b64encode(image_bytes).decode("ascii")
        data_url = f"data:{mime_type};base64,{b64}"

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
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": user_prompt},
                            {"type": "image_url", "image_url": {"url": data_url, "detail": "high"}},
                        ],
                    },
                ],
                "temperature": self.config.temperature,
            }
            if self.config.provider in {"openai", "openrouter"}:
                payload["response_format"] = {"type": "json_object"}
            resp = self._send(url, headers, payload, self.config.timeout, cancel_event)
            msg = resp["choices"][0]["message"]
            content = msg.get("content")
            if isinstance(content, list):
                content = "".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
            if not isinstance(content, str) or not content.strip():
                raise ValueError("Vision LLM returned empty content.")
            return extract_json_object(content)

        if wire_format == "gemini":
            encoded_model = urllib.parse.quote(model, safe="-_.")
            url = f"{base_url}/models/{encoded_model}:generateContent?key={urllib.parse.quote(api_key, safe='')}"
            headers = {"Content-Type": "application/json"}
            headers.update(self.config.extra_headers)
            payload = {
                "systemInstruction": {"parts": [{"text": system_prompt}]},
                "contents": [
                    {
                        "role": "user",
                        "parts": [
                            {"text": user_prompt},
                            {"inlineData": {"mimeType": mime_type, "data": b64}},
                        ],
                    }
                ],
                "generationConfig": {
                    "temperature": self.config.temperature,
                    "responseMimeType": "application/json",
                },
            }
            resp = self._send(url, headers, payload, self.config.timeout, cancel_event)
            parts = resp["candidates"][0]["content"]["parts"]
            text = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict))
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
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "image",
                                "source": {"type": "base64", "media_type": mime_type, "data": b64},
                            },
                            {"type": "text", "text": user_prompt},
                        ],
                    }
                ],
            }
            resp = self._send(url, headers, payload, self.config.timeout, cancel_event)
            blocks = resp.get("content", [])
            text = "".join(
                str(b.get("text", "")) for b in blocks if isinstance(b, dict) and b.get("type", "text") == "text"
            )
            return extract_json_object(text)

        raise ValueError(f"Unsupported wire format: {wire_format}")

    def edit_image_native(
        self,
        prompt: str,
        image_bytes: bytes,
        mime_type: str = "image/png",
        *,
        cancel_event: threading.Event | None = None,
    ) -> bytes:
        """Edit an image natively via Gemini image generation, OpenAI /images/edits, or chat image modalities."""
        wire_format, base_url, api_key, model = self._resolve_checked()
        if wire_format == "anthropic":
            raise ValueError(
                "Anthropic Claude does not support native image editing. "
                "Switch to 'Vision + Text Overlay' mode or select a Gemini / OpenAI image model."
            )

        b64 = base64.b64encode(image_bytes).decode("ascii")
        data_url = f"data:{mime_type};base64,{b64}"

        if wire_format == "gemini":
            encoded_model = urllib.parse.quote(model, safe="-_.")
            url = f"{base_url}/models/{encoded_model}:generateContent?key={urllib.parse.quote(api_key, safe='')}"
            headers = {"Content-Type": "application/json"}
            headers.update(self.config.extra_headers)
            payload: dict[str, Any] = {
                "contents": [
                    {
                        "role": "user",
                        "parts": [
                            {"text": prompt},
                            {"inlineData": {"mimeType": mime_type, "data": b64}},
                        ],
                    }
                ],
                "generationConfig": {"responseModalities": ["IMAGE", "TEXT"]},
            }
            resp = self._send(url, headers, payload, self.config.timeout, cancel_event)
            candidates = resp.get("candidates") or []
            for cand in candidates:
                parts = (cand.get("content") or {}).get("parts") or []
                for part in parts:
                    if not isinstance(part, dict):
                        continue
                    inline = part.get("inlineData") or part.get("inline_data")
                    if isinstance(inline, dict) and inline.get("data"):
                        return base64.b64decode(str(inline["data"]))
            raise RuntimeError(
                f"Model '{model}' returned text without an edited image. "
                "Select an image-editing model (for example gemini-2.5-flash-image) or use 'Vision + Text Overlay' mode."
            )

        if wire_format == "openai_compat":
            def _call_chat_image_edit() -> bytes:
                url = f"{base_url}/chat/completions"
                headers = {"Content-Type": "application/json"}
                if api_key:
                    headers["Authorization"] = f"Bearer {api_key}"
                headers.update(self.config.extra_headers)
                payload = {
                    "model": model,
                    "modalities": ["image", "text"],
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": prompt},
                                {"type": "image_url", "image_url": {"url": data_url}},
                            ],
                        }
                    ],
                }
                resp = self._send(url, headers, payload, self.config.timeout, cancel_event)
                msg = (resp.get("choices") or [{}])[0].get("message") or {}
                for img_item in msg.get("images") or []:
                    if not isinstance(img_item, dict):
                        continue
                    if img_item.get("b64_json"):
                        raw = _extract_image_bytes_from_data_url(str(img_item["b64_json"]))
                        if raw:
                            return raw
                    img_url_obj = img_item.get("image_url")
                    if isinstance(img_url_obj, dict) and img_url_obj.get("url"):
                        u = str(img_url_obj["url"])
                        raw = _extract_image_bytes_from_data_url(u)
                        if raw:
                            return raw
                        if u.startswith(("http://", "https://")):
                            return self._download_bytes(u, self.config.timeout, cancel_event)
                    elif isinstance(img_url_obj, str):
                        raw = _extract_image_bytes_from_data_url(img_url_obj)
                        if raw:
                            return raw
                content = msg.get("content")
                if isinstance(content, list):
                    for part in content:
                        if not isinstance(part, dict):
                            continue
                        if isinstance(part.get("image_url"), dict) and part["image_url"].get("url"):
                            u = str(part["image_url"]["url"])
                            raw = _extract_image_bytes_from_data_url(u)
                            if raw:
                                return raw
                            if u.startswith(("http://", "https://")):
                                return self._download_bytes(u, self.config.timeout, cancel_event)
                        inline = part.get("inline_data") or part.get("inlineData")
                        if isinstance(inline, dict) and inline.get("data"):
                            return base64.b64decode(str(inline["data"]))
                elif isinstance(content, str):
                    raw = _extract_image_bytes_from_data_url(content)
                    if raw:
                        return raw
                raise RuntimeError(
                    f"Model '{model}' did not return an edited image in chat completions. "
                    "Use an image-edit model (such as gemini-2.5-flash-image or gpt-image-1) or switch to 'Vision + Text Overlay'."
                )

            def _call_openai_images_edits() -> bytes:
                url = f"{base_url}/images/edits"
                ext = "png" if "png" in mime_type else ("webp" if "webp" in mime_type else "jpg")
                body_bytes, content_type = _multipart_form_data(
                    {"model": model, "prompt": prompt},
                    [("image", f"image.{ext}", mime_type, image_bytes)],
                )
                headers = {"Content-Type": content_type}
                if api_key:
                    headers["Authorization"] = f"Bearer {api_key}"
                headers.update(self.config.extra_headers)
                resp = self._send_raw(url, headers, body_bytes, self.config.timeout, cancel_event)
                items = resp.get("data") or []
                if not items or not isinstance(items[0], dict):
                    raise RuntimeError("Image edit response did not include any image data.")
                first = items[0]
                if first.get("b64_json"):
                    return base64.b64decode(str(first["b64_json"]))
                if first.get("url"):
                    return self._download_bytes(str(first["url"]), self.config.timeout, cancel_event)
                raise RuntimeError("Image edit response item contained neither b64_json nor url.")

            if self.config.provider == "openrouter" or "gemini" in model.lower():
                return _call_chat_image_edit()

            try:
                return _call_openai_images_edits()
            except RuntimeError as exc:
                msg = str(exc)
                if self.config.provider == "openai_compat" and any(
                    code in msg for code in ("LLM HTTP 400", "LLM HTTP 404", "LLM HTTP 405", "LLM HTTP 422")
                ):
                    return _call_chat_image_edit()
                raise

        raise ValueError(f"Unsupported wire format: {wire_format}")
