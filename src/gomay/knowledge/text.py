"""Vietnamese text normalisation shared by memory, retrieval and support."""

import re
import unicodedata

_WORD = re.compile(r"[^\W_]+")
_SENTENCE_END = re.compile(r"(?<=[.!?;])\s+|\n+")
SKU = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{2}[0-9]{2})(?![A-Za-z0-9])")


def fold(text: str) -> str:
    """Lowercase and drop diacritics so "Đổi trả" and "doi tra" compare equal."""
    text = unicodedata.normalize("NFD", text.casefold().replace("đ", "d"))
    return "".join(c for c in text if not unicodedata.combining(c))


def words(text: str) -> list[str]:
    """Accented, lowercased words."""
    return _WORD.findall(unicodedata.normalize("NFC", text).casefold())


def folded_words(text: str) -> list[str]:
    return _WORD.findall(fold(text))


def normalise(text: str) -> str:
    """Folded words joined by one space. Use it to match phrases, never to display."""
    return " ".join(folded_words(text))


def has_phrase(haystack: str, phrase: str) -> bool:
    """Whole-word phrase test. Both sides must already be normalised."""
    return f" {phrase} " in f" {haystack} "


def has_accents(text: str) -> bool:
    return fold(text) != unicodedata.normalize("NFC", text).casefold()


def sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_END.split(text) if s.strip()]


def find_skus(text: str) -> list[str]:
    """SKU codes in order of appearance, uppercased and without duplicates."""
    return list(dict.fromkeys(m.upper() for m in SKU.findall(text)))
