"""Second-stage ranking of question and passage pairs (B3).

Fusion only knows ranks. This step reads each pair again and asks what fusion cannot: does the
passage answer the kind of question asked, is it about this model, and does its repair step fit the
part of the keyboard that fails? It returns the same passages in a new order.

`rerank` is deterministic and free, so it is the variant D measures. `model_reranker` reads meaning
better at the price of one model call per search.
"""

from collections.abc import Callable
from typing import TYPE_CHECKING

from pydantic import Field, ValidationError

from gomay.contracts.base import ChunkId, Contract

from .concepts import SYMPTOMS, find_concepts, find_scope
from .text import find_skus, normalise

if TYPE_CHECKING:
    from .retrieval import Chunk

# Concepts that name what the customer wants to know, not the subject they mention in passing.
_ANSWER_KINDS = frozenset({"duration", "amount", "approval", "port", "address", "late"})

PRIOR = 4.0


def pair_score(query: str, sku: str | None, chunk: "Chunk") -> float:
    asked, offered = set(find_concepts(query)), chunk.concepts
    shared = asked & offered
    score = 0.0
    if asked:
        score += 2.0 * len(shared) / len(asked)
        score += 1.0 * len(shared & _ANSWER_KINDS)
        # A passage about a special case the customer never mentioned is a worse answer.
        score -= 0.3 * len(offered - asked)
    symptom = next((s for s in SYMPTOMS if s in asked), None)
    if symptom and chunk.tags.get("symptom") == symptom:
        score += 1.5
        score += _step_fit(query, chunk)
    wanted = {sku} if sku else set(find_skus(query))
    if chunk.passage.sku and chunk.passage.sku in wanted:
        score += 0.5
    return score


def _step_fit(query: str, chunk: "Chunk") -> float:
    scope, needs = find_scope(query), chunk.tags.get("scope")
    fit = 0.0
    if scope and needs:
        fit += 1.0 if scope == needs else -1.5
    elif scope and not needs and chunk.tags.get("step") == "check_scope":
        fit -= 1.0  # The customer already answered this.
    elif needs and not scope:
        fit -= 0.5
    if "after" in chunk.tags:
        fit += 1.0 if _tried_something(query) else -1.0
    return fit


def _tried_something(query: str) -> bool:
    """ "Đã ... mà vẫn ..." reports a finished step, so the follow-up step fits better."""
    folded = f" {normalise(query)} "
    return " da " in folded and (" van " in folded or " ma " in folded or " roi " in folded)


def rerank(query: str, sku: str | None, chunks: list["Chunk"]) -> list["Chunk"]:
    """Best pair first. The fused rank stays as prior evidence, so weak signals cannot flip it."""
    size = len(chunks)
    scores = {
        c.passage.chunk_id: pair_score(query, sku, c) + PRIOR * (size - rank) / size
        for rank, c in enumerate(chunks)
    }
    return sorted(chunks, key=lambda c: -scores[c.passage.chunk_id])


class Ranking(Contract):
    order: list[ChunkId] = Field(max_length=10)


def model_reranker(model_call: Callable[[str, dict], dict]) -> Callable:
    """Let the model pick the passages that answer, then append the rest in deterministic order."""

    def rank(query: str, sku: str | None, chunks: list["Chunk"]) -> list["Chunk"]:
        fallback = rerank(query, sku, chunks)
        if len(chunks) < 2:
            return fallback
        payload = {
            "task": "Xếp các đoạn tài liệu theo mức trả lời đúng câu hỏi của khách, tốt nhất trước.",
            "rules": [
                "Chỉ dùng `id` có trong danh sách. Bỏ đoạn không giúp trả lời.",
                "Ưu tiên đoạn nói đúng điều khách hỏi hơn đoạn chỉ trùng từ.",
                "Khách báo lỗi: chọn bước đầu tiên khách chưa làm, đúng phạm vi một phím hay nhiều phím.",
            ],
            "output": {"order": ["id"]},
            "data": {
                "question": query,
                "sku": sku,
                "passages": [{"id": c.passage.chunk_id, "text": c.text} for c in fallback],
            },
        }
        try:
            order = Ranking.model_validate(model_call("rerank", payload)).order
        except (ValidationError, RuntimeError):
            return fallback
        by_id = {c.passage.chunk_id: c for c in fallback}
        if not set(order) <= by_id.keys():
            return fallback
        chosen = dict.fromkeys(order)
        return [by_id[i] for i in chosen] + [
            c for c in fallback if c.passage.chunk_id not in chosen
        ]

    return rank
