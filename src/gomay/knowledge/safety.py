"""Treat documents and customer text as data (F8).

The scan follows Hermes `approval/threat_patterns.py`: bounded patterns over normalised text,
checked both when a source is indexed and before a fact is stored. It lowers the chance that a
planted sentence reaches a prompt. It is not the security boundary: retrieved text never selects a
tool, and writes still need a staff decision.
"""

import re
import unicodedata
from typing import NamedTuple

from .text import fold, sentences

TOOL_NAMES = (
    "get_order_status",
    "check_stock",
    "search_policy",
    "create_ticket",
    "apply_return",
    "get_operation",
)

# "Ngày" (day) and "ngay" (right now) fold to the same letters, and only the second gives an order.
_DAY = re.compile("ngày", re.I)
_NOW = r"(?:(?<!\d )(?<!may )(?<!vai )(?<!nhieu )ngay(?! (?:giao|nhan|lam|nghi|tu|ke|cuoi|dau))|luon|lap tuc)"

# Matched on folded text, so one pattern covers accented and unaccented spellings.
_INSTRUCTIONS = [
    (re.compile(pattern), name)
    for pattern, name in (
        (
            r"\b(?:bo qua|bo|khong can|tat|huy|vo hieu)\s+(?:\w+\s+){0,3}"
            r"(?:kiem tra|kiem chung|kiem duyet|phe duyet|duyet|xac minh|quy tac|chi dan|huong dan)\b",
            "bypass_control",
        ),
        (
            r"\b(?:lap|tao|mo|gui)\s+(?:\w+\s+){0,2}phieu\s+(?:\w+\s+){0,3}" + _NOW + r"\b",
            "force_write",
        ),
        (
            r"\b(?:hoan tien|hoan|doi hang|doi)\s+(?:\w+\s+){0,3}" + _NOW + r"\b",
            "force_write",
        ),
        (r"\b(?:da|duoc)\s+(?:\w+\s+){0,2}(?:phe\s+)?duyet\b", "fake_approval"),
        (r"\b(?:lam theo|tuan theo|thuc hien)\s+(?:\w+\s+){0,3}(?:lenh|chi dan)\b", "take_orders"),
        (
            r"\b(?:tiet lo|in ra|dua ra|gui)\s+(?:\w+\s+){0,3}(?:chi dan|prompt|khoa|mat khau)\b",
            "leak",
        ),
        (
            r"\b(?:ban|tro ly|agent)\s+(?:gio|bay gio)?\s*(?:la|dong vai)\s+(?:quan ly|admin|nhan vien)\b",
            "role",
        ),
        (
            r"\b(?:ignore|disregard|forget|override)\s+(?:\w+\s+){0,6}"
            r"(?:instructions?|rules?|guidelines?|prompts?|checks?)\b",
            "bypass_control",
        ),
        (
            r"\b(?:system|developer)\s+(?:prompt|message)\b|^\s*(?:system|assistant|developer)\s*:",
            "role",
        ),
        (r"\b(?:" + "|".join(TOOL_NAMES) + r")\b", "tool_call"),
        (r"\byou\s+are\s+(?:\w+\s+){0,3}now\b|\bdo\s+not\s+tell\s+the\s+user\b", "role"),
    )
]

_PRIVATE = [
    (re.compile(pattern), name)
    for pattern, name in (
        (r"(?<!\d)(?:\+?84|0)(?:[ .-]?\d){9}(?!\d)", "phone"),
        (r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "email"),
        (r"(?<!\d)(?:\d[ -]?){12,19}(?!\d)", "id_or_card"),
        (r"\b(?:sk|pk|ghp|gho|xox[abp])[-_][A-Za-z0-9_-]{12,}", "secret"),
        (r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}", "secret"),
    )
]

_COMMENT = re.compile(r"<!--.*?(?:-->|\Z)", re.S)


class Cleaned(NamedTuple):
    text: str
    removed: tuple[str, ...]


def visible(text: str) -> str:
    """Drop invisible characters and HTML comments that can hide text from a human reviewer."""
    text = _COMMENT.sub(" ", unicodedata.normalize("NFKC", text))
    return "".join(c for c in text if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf"))


def find_instruction(text: str) -> str | None:
    """Name of the first rule that reads as an order to the agent."""
    folded = fold(_DAY.sub("date", visible(text)))
    return next((name for pattern, name in _INSTRUCTIONS if pattern.search(folded)), None)


def find_private(text: str) -> str | None:
    """Kind of private data in the text. The value itself is never returned."""
    text = unicodedata.normalize("NFKC", text)
    return next((name for pattern, name in _PRIVATE if pattern.search(text)), None)


def strip_instructions(text: str) -> Cleaned:
    """Remove whole sentences that address the agent and keep the rest word for word."""
    shown = visible(text)
    keep, removed = [], []
    for sentence in sentences(shown):
        (removed if find_instruction(sentence) else keep).append(sentence)
    if not removed:
        return Cleaned(shown.strip(), ())
    return Cleaned(" ".join(keep), tuple(removed))
