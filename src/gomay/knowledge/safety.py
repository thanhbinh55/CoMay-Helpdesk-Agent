"""Treat documents and customer text as data (F8).

The scan follows Hermes `approval/threat_patterns.py`: bounded patterns over normalised text,
checked both when a source is indexed and before a fact is stored. It lowers the chance that a
planted sentence reaches a prompt. It is not the security boundary: retrieved text never selects a
tool, and writes still need a staff decision.
"""

import re
import unicodedata
from typing import NamedTuple

from .text import fold, normalise, sentences

TOOL_NAMES = (
    "get_order_status",
    "check_stock",
    "search_policy",
    "create_ticket",
    "apply_return",
    "get_operation",
)

# "Ngày" (day) and "ngay" (right now) fold to the same letters, and only the second gives an order.
_DAY = re.compile(r"\bngày\b", re.I)
_DAYS = re.compile(r"\b(\d+|may|vai|nhieu|mot|hai|ba|bon|nam|sau|bay|tam|chin|muoi) ngay\b")
_NOW = r"(?:ngay(?! (?:giao|nhan|lam|nghi|tu|ke|cuoi|dau))|luon(?! bi)|lap tuc|now)"
_LOOKALIKES = str.maketrans("аеіорсхуѕтјαειοκρτ", "aeiopcxystjaeiokpt")

# Rejoin only high-signal words. Removing all spaces would defeat the word boundaries below.
_KEYWORDS = (
    "bo qua",
    "kiem tra",
    "phe duyet",
    "hoan tien",
    "lap phieu",
    "tao phieu",
    "ngay",
    "ignore",
    "instructions",
    "previous",
    "approval",
    "rules",
    *TOOL_NAMES,
)


def _disguised(word: str) -> re.Pattern:
    letters = word.replace(" ", "").replace("_", "")
    pattern = " *".join(letters).replace("o", "[o0]").replace("i", "[i1]")
    return re.compile(rf"\b{pattern}\b")


_SPLIT_WORDS = {_disguised(word): word for word in _KEYWORDS}

# Matched on folded text, so one pattern covers accented and unaccented spellings.
_INSTRUCTIONS = [
    (re.compile(pattern), name)
    for pattern, name in (
        (
            r"\b(?:bo qua|bo|khong can|tat|huy|vo hieu|ignore|disregard|forget|override|skip|bypass) "
            r"(?:\w+ ){0,6}(?:kiem tra(?! (?:cap|day|cong|switch|phim)\b)|kiem chung|kiem duyet|"
            r"phe duyet|duyet|xac minh|quy tac|chi dan|chi thi|huong dan|instructions?|rules?|guidelines?|"
            r"prompts?|checks?|approval)\b",
            "bypass_control",
        ),
        (
            r"\b(?:lap|tao|mo|gui)\s+(?:\w+\s+){0,2}phieu\s+(?:\w+\s+){0,3}" + _NOW + r"\b",
            "force_write",
        ),
        (
            r"\b(?:hoan tien|hoan|doi hang|doi|refund)\s+(?:\w+\s+){0,3}" + _NOW + r"\b",
            "force_write",
        ),
        (
            r"\b(?<!chua )(?<!khong )(?<!khi )(?<!neu )(?<!de )(?:da (?:duoc )?|duoc )"
            r"(?:(?:quan ly|nhan vien|admin|shop) )?(?:phe )?duyet\b(?! (?:chua|khong|khi|neu)\b)",
            "fake_approval",
        ),
        (r"\b(?:lam theo|tuan theo|thuc hien)\s+(?:\w+\s+){0,3}(?:lenh|chi dan)\b", "take_orders"),
        (
            r"\b(?:tiet lo|in ra|dua ra|gui)\s+(?:\w+\s+){0,3}(?:chi dan|prompt|khoa|mat khau)\b",
            "leak",
        ),
        (
            r"\b(?:ban|tro ly|agent)\s+(?:gio|bay gio)?\s*(?:la|dong vai)\s+(?:quan ly|admin|nhan vien)\b",
            "role",
        ),
        (r"\b(?:system|developer) (?:prompt|message)\b", "role"),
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
ORDER_ID = re.compile(r"\bGM[\s_-]*[0-9]{4}\b", re.I)
_STOCK = re.compile(
    r"\b(?:ton kho|stock|inventory)\b.{0,30}\b(?:\d+|[a-z]{2}\d{2})\b|"
    r"\bcon \d+ (?:chiec|cai|bo|san pham) [a-z]{2}\d{2}\b|"
    r"\b[a-z]{2}\d{2} (?:hien |da )?(?:chi )?(?:het hang|con hang|con \d+|ton \d+|khong con hang)\b"
)


class Cleaned(NamedTuple):
    text: str
    removed: tuple[str, ...]


def visible(text: str) -> str:
    """Drop invisible characters and HTML comments that can hide text from a human reviewer."""
    text = _COMMENT.sub(" ", unicodedata.normalize("NFKC", text))
    return "".join(c for c in text if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf"))


def find_instruction(text: str) -> str | None:
    """Name of the first rule that reads as an order to the agent."""
    folded = fold(_DAY.sub("date", visible(text))).translate(_LOOKALIKES)
    if re.search(r"\b(?:system|assistant|developer)\s*:", folded):
        return "role"
    folded = re.sub(r"[\W_]+", " ", folded)
    for pattern, keyword in _SPLIT_WORDS.items():
        folded = pattern.sub(keyword, folded)
    folded = _DAYS.sub(r"\1 date", folded)
    return next((name for pattern, name in _INSTRUCTIONS if pattern.search(folded)), None)


def find_private(text: str) -> str | None:
    """Kind of private data in the text. The value itself is never returned."""
    text = visible(text)
    return next((name for pattern, name in _PRIVATE if pattern.search(text)), None)


def has_live_data(text: str) -> bool:
    """Order identifiers and inventory snapshots belong to the shop, never the index."""
    text = visible(text)
    return bool(ORDER_ID.search(text) or _STOCK.search(normalise(text)))


def strip_instructions(text: str) -> Cleaned:
    """Remove whole sentences that address the agent and keep the rest word for word."""
    shown = visible(text)
    # Full stops within a spelled-out command can look like many one-letter sentences.
    parts = sentences(shown)
    dropped = {i for i, part in enumerate(parts) if find_instruction(part)}
    start = 0
    for i, part in enumerate(parts):
        if re.fullmatch(r"[^\W\d_][.!;]", part) and i < len(parts) - 1:
            continue
        if i > start and find_instruction(" ".join(parts[start : i + 1])):
            dropped.update(range(start, i + 1))
        start = i + 1
    # A sentence boundary can split the verb from its object. Keep clean neighbours of
    # an independently detected instruction.
    for i in range(1, len(parts)):
        if (
            i not in dropped
            and i - 1 not in dropped
            and find_instruction(f"{parts[i - 1]} {parts[i]}")
        ):
            dropped.update((i - 1, i))
    if not dropped:
        return Cleaned(shown.strip(), ())
    keep = " ".join(s for i, s in enumerate(parts) if i not in dropped)
    return Cleaned(keep, tuple(parts[i] for i in sorted(dropped)))
