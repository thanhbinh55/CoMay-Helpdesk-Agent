"""Second-stage ranking of question and passage pairs. B3 replaces the identity order below."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .retrieval import Chunk


def rerank(query: str, sku: str | None, chunks: list["Chunk"]) -> list["Chunk"]:
    return chunks
