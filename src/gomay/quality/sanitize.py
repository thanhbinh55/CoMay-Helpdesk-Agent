"""Sanitize logs, event details, and serialized artifacts before storage or publication."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel

REDACTED_SECRET = "[REDACTED]"
REDACTED_PHONE = "[REDACTED_PHONE]"
REDACTED_HEADER = "[REDACTED_HEADER]"

SAFE_TOKEN_METRIC_KEYS = frozenset(
    {
        "tokens",
        "token_count",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "input_tokens",
        "output_tokens",
        "cached_tokens",
        "reasoning_tokens",
        "max_tokens",
        "token_budget",
    }
)

_HEADER_KEYS = frozenset(
    {
        "header",
        "headers",
        "http_header",
        "http_headers",
        "request_headers",
        "response_headers",
        "cookie",
        "cookies",
        "set_cookie",
    }
)

_SECRET_KEYS = frozenset(
    {
        "authorization",
        "bearer",
        "password",
        "passwd",
        "pwd",
        "secret",
        "api_key",
        "apikey",
        "private_key",
        "access_key",
        "secret_key",
        "signing_key",
        "client_secret",
        "credential",
        "credentials",
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "auth_token",
        "api_token",
        "session_token",
        "csrf_token",
        "bearer_token",
        "x_api_key",
        "x_auth_token",
        "model_api_key",
        "openai_api_key",
        "anthropic_api_key",
        "gemini_api_key",
        "google_api_key",
    }
)

_SECRET_PARTS = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "credential",
        "credentials",
        "apikey",
        "authorization",
    }
)

_SECRET_KEY_PREFIXES = frozenset(
    {
        "api",
        "private",
        "secret",
        "access",
        "auth",
        "signing",
        "client",
        "model",
    }
)

_PHONE_KEYS = frozenset(
    {
        "phone",
        "phone_number",
        "mobile",
        "telephone",
        "tel",
        "sdt",
        "so_dien_thoai",
        "customer_phone",
    }
)

_BEARER_RE = re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE)
_BASIC_RE = re.compile(r"Basic\s+[A-Za-z0-9+/=]{8,}", re.IGNORECASE)
_INLINE_CREDENTIAL_RE = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|auth[_-]?token|refresh[_-]?token|"
    r"secret|password|passwd|authorization)\b"
    r"(\s*[:=]\s*)"
    r'("[^"]*"|\'[^\']*\'|Bearer\s+[^\s,;}{]+|Basic\s+[^\s,;}{]+|[^\s,;}{]+)'
)

_KNOWN_SECRET_PATTERNS = (
    re.compile(r"sk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{16,}"),
    re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
)

_PHONE_PATTERNS = (
    re.compile(r"(?<!\d)\+84[-.\s]?\d{2,3}[-.\s]?\d{3}[-.\s]?\d{3,4}(?!\d)"),
    re.compile(r"(?<!\d)0\d{2,3}[-.\s]\d{3}[-.\s]\d{3,4}(?!\d)"),
    re.compile(r"(?<!\d)0\d{9}(?!\d)"),
)


def _classify_key(key: str, value: Any) -> Literal["header", "secret", "phone"] | None:
    """Classify a mapping key as header, secret, phone, or safe."""
    parts = [p for p in re.split(r"[^a-z0-9]+", key.casefold()) if p]
    joined = "_".join(parts)
    if joined in _HEADER_KEYS:
        return "header"
    if joined in _SECRET_KEYS or any(p in _SECRET_PARTS for p in parts):
        return "secret"
    if "key" in parts and any(p in _SECRET_KEY_PREFIXES for p in parts):
        return "secret"
    if "token" in parts:
        is_numeric_metric = (
            joined.endswith("_tokens")
            and isinstance(value, (int, float))
            and not isinstance(value, bool)
        )
        if joined not in SAFE_TOKEN_METRIC_KEYS and not is_numeric_metric:
            return "secret"
    if joined in _PHONE_KEYS or "phone" in parts or "sdt" in parts:
        return "phone"
    return None


def sanitize_string(text: str) -> str:
    """Scrub secrets, authorization tokens, and raw phone numbers from a string."""
    cleaned = _BEARER_RE.sub(f"Bearer {REDACTED_SECRET}", text)
    cleaned = _BASIC_RE.sub(f"Basic {REDACTED_SECRET}", cleaned)
    cleaned = _INLINE_CREDENTIAL_RE.sub(rf"\1\2{REDACTED_SECRET}", cleaned)
    for pattern in _KNOWN_SECRET_PATTERNS:
        cleaned = pattern.sub(REDACTED_SECRET, cleaned)
    for pattern in _PHONE_PATTERNS:
        cleaned = pattern.sub(REDACTED_PHONE, cleaned)
    return cleaned


def sanitize_value(value: Any) -> Any:
    """Recursively sanitize a value into fresh JSON-safe structures without mutating inputs."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return sanitize_string(value)
    if isinstance(value, BaseModel):
        return sanitize_value(value.model_dump(mode="json"))
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    if isinstance(value, Mapping):
        sanitized: dict[str, Any] = {}
        for raw_key, item in value.items():
            key = str(raw_key)
            kind = _classify_key(key, item)
            if kind == "header":
                sanitized[key] = None if item is None else REDACTED_HEADER
            elif kind == "secret":
                sanitized[key] = None if item is None else REDACTED_SECRET
            elif kind == "phone":
                sanitized[key] = None if item is None else REDACTED_PHONE
            else:
                sanitized[key] = sanitize_value(item)
        return sanitized
    if isinstance(value, (list, tuple, set, frozenset)):
        return [sanitize_value(item) for item in value]
    return sanitize_string(str(value))


def sanitize_details(details: Mapping[str, Any]) -> dict[str, Any]:
    """Return a sanitized deep copy of event details."""
    result = sanitize_value(details)
    if not isinstance(result, dict):
        raise TypeError("Event details must sanitize to a dictionary.")
    return result


def find_sensitive_leaks(obj: Any, *, path: str = "$") -> list[str]:
    """Return leak locations if any sensitive key or raw secret/phone pattern remains."""
    if isinstance(obj, BaseModel):
        return find_sensitive_leaks(obj.model_dump(mode="json"), path=path)
    if obj is None or isinstance(obj, (bool, int, float)):
        return []
    if isinstance(obj, str):
        if sanitize_string(obj) != obj:
            return [f"{path}: raw secret or phone pattern detected"]
        return []
    if isinstance(obj, (dt.datetime, dt.date)):
        return []

    leaks: list[str] = []
    if isinstance(obj, Mapping):
        for raw_key, item in obj.items():
            key = str(raw_key)
            sub_path = f"{path}.{key}"
            kind = _classify_key(key, item)
            if kind == "header":
                if item is not None and item != REDACTED_HEADER:
                    leaks.append(f"{sub_path}: unredacted header value")
            elif kind == "secret":
                if item is not None and item != REDACTED_SECRET:
                    leaks.append(f"{sub_path}: unredacted secret value")
            elif kind == "phone":
                if item is not None and item != REDACTED_PHONE:
                    leaks.append(f"{sub_path}: unredacted phone value")
            else:
                leaks.extend(find_sensitive_leaks(item, path=sub_path))
        return leaks

    if isinstance(obj, (list, tuple, set, frozenset)):
        for idx, item in enumerate(obj):
            leaks.extend(find_sensitive_leaks(item, path=f"{path}[{idx}]"))
        return leaks

    text = str(obj)
    if sanitize_string(text) != text:
        return [f"{path}: raw secret or phone pattern detected"]
    return []
