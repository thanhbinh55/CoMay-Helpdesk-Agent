"""Scrub untrusted text before logging or passing it to a model, including nested tool data."""

import hashlib
import re
import unicodedata

from gomay.quality.sanitize import sanitize_string

PHONE = re.compile(r"(?<!\d)(?:\+?84|0)(?:[ .()-]?\d){9}(?!\d)")
_SECRET = re.compile(
    r"(?:sk|pk|ghp|gho|xox[abp])[-_][A-Za-z0-9_-]{10,}|"
    r"\bbearer\s+[A-Za-z0-9._~+/=-]{8,}|"
    r"(?<!\d)(?:\d[ -]?){12,19}(?!\d)|[\w.+-]+@[\w-]+(?:\.[\w-]+)+",
    re.I,
)
_FIELD = re.compile(r"(?:api[_-]?key|password|authorization|secret|access[_-]?token|phone)", re.I)
_CREDENTIAL = re.compile(
    r"""(\b(?:api[_-]?key|access[_-]?token|password|secret)["']?\s*[:=]\s*["']?)([^\s"',}]+)""",
    re.I,
)
_MASK = "[đã lọc]"


def redact(text: str) -> str:
    if not text.isascii():
        text = "".join(c for c in text if unicodedata.category(c) != "Cf")
    text = _CREDENTIAL.sub(r"\g<1>***", text)
    return sanitize_string(_SECRET.sub(_MASK, PHONE.sub("[số điện thoại]", text)))


def scrub(value):
    if isinstance(value, dict):
        clean = {}
        for key, item in value.items():
            field = redact(key) if isinstance(key, str) else key
            clean[field] = _MASK if item and _FIELD.fullmatch(str(key)) else scrub(item)
        return clean
    if isinstance(value, (list, tuple)):
        return [scrub(item) for item in value]
    if isinstance(value, int) and PHONE.fullmatch(str(value)):
        return _MASK
    return redact(value) if isinstance(value, str) else value


def log_id(value: str) -> str:
    """Keep private ids distinct when they also name a directory or a file."""
    if redact(value) == value:
        return value
    return "id-" + hashlib.sha256(value.encode()).hexdigest()
