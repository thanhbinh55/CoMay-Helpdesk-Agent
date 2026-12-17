"""Search, check the evidence, rewrite once (module 06).

`search` is any `(query, sku) -> passages`. A passes a function that goes through the gateway, so both
attempts are audited and counted against the turn budget. The rewrite follows Hermes
`query_rewrite.py`: the model only phrases a query, and an answer that looks like anything else is
dropped in favour of a deterministic one.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass

from pydantic import Field, ValidationError

from gomay.contracts.base import Contract, Text
from gomay.contracts.knowledge import Passage

from .concepts import SYMPTOMS, find_concepts
from .retrieval import TOP_K, default_policies, in_scope
from .safety import ORDER_ID, find_instruction, find_private, has_live_data
from .text import find_skus, fold, normalise, words

Search = Callable[[str, str | None], list[Passage]]
ModelCall = Callable[[str, dict], dict]

# Readable search terms for each concept. A rewrite swaps the customer's wording for the documents'.
TERMS = {
    "exchange": "đổi trả sản phẩm",
    "refund": "hoàn tiền",
    "duration": "thời hạn bao nhiêu ngày",
    "defect_check": "kiểm nhận lỗi",
    "same_sku": "cùng mã SKU",
    "approval": "quản lý duyệt yêu cầu",
    "out_of_stock": "không còn hàng",
    "amount": "số tiền thực trả",
    "receipt": "mã giao dịch hoàn tiền",
    "warranty": "bảo hành lỗi sản xuất",
    "damage": "vào nước, rơi vỡ, tự sửa",
    "delivery": "thời gian vận chuyển",
    "late": "đơn trễ hơn dự kiến",
    "address": "đổi địa chỉ nhận hàng",
    "port": "kết nối có dây cổng USB-C",
    "switch_swap": "thay switch hot-swap",
    "switch_fit": "switch lắp vừa",
    "double_type": "gõ một lần ra hai ký tự",
    "dead_key": "phím không nhận",
    "no_connect": "máy tính không nhận bàn phím",
}
# These qualify a topic, but cannot establish relevance by themselves.
SHAPE = frozenset({"duration", "amount"})
_QUANTITY = re.compile(
    r"\b(?:mot|hai|ba|bon|nam|sau|bay|tam|chin|muoi|tram|nghin|trieu) "
    r"(?:ngay|tuan|thang|nam|gio|dong)\b"
)


def outside_policy(question: str) -> bool:
    """A product feature in a price or live lookup question is just a qualifier."""
    text = normalise(question)
    if ORDER_ID.search(question) and re.search(r"\b(?:da|dang|chua|tinh trang|toi dau)\b", text):
        return True
    return bool(
        re.search(
            r"\b(?:gia ban|phi (?:ship|giao hang|van chuyen)|con hang khong|muon doi (?:cap|cong))\b",
            text,
        )
    )


def trusted(question: str, passage: Passage) -> bool:
    """A citation must retain the approved text, model and version through both passes."""
    chunk = default_policies().by_id.get(passage.chunk_id)
    models = set(find_skus(question))
    return (
        chunk is not None and chunk.passage == passage and (not models or in_scope(passage, models))
    )


@dataclass(frozen=True)
class Assessment:
    enough: bool
    missing: tuple[str, ...]


@dataclass(frozen=True)
class Research:
    passages: list[Passage]
    queries: list[str]
    assessment: Assessment

    @property
    def rewritten(self) -> bool:
        return len(self.queries) > 1


class _Rewrite(Contract):
    query: Text = Field(max_length=200)


def topics(question: str) -> list[str]:
    """What the answer has to cover. In "phím kẹt, đổi được không?" the fault is only background."""
    concepts = find_concepts(question)
    asked = [c for c in concepts if c not in SHAPE]
    if not asked and "duration" in concepts and "đổi" in words(question):
        return ["exchange"]
    if "address" in asked and "exchange" in asked and "doi hang" not in normalise(question):
        asked.remove("exchange")
    policy = [c for c in asked if c not in SYMPTOMS]
    return policy or asked


def covers(passage: Passage) -> set[str]:
    chunk = default_policies().by_id.get(passage.chunk_id)
    if chunk and chunk.passage == passage:
        if "symptom" in chunk.tags:
            return {chunk.tags["symptom"]}
        concepts = set(chunk.concepts)
        # "Đổi địa chỉ" and a refund's reference to the exchange window are incidental.
        if "address" in concepts or passage.chunk_id.startswith("hoan-tien#"):
            concepts.discard("exchange")
        return concepts
    return set(find_concepts(passage.content))


def relevant(question: str, passage: Passage) -> set[str]:
    """A number is evidence only for the topic it qualifies."""
    if outside_policy(question) or not trusted(question, passage):
        return set()
    asked = set(topics(question))
    offered = covers(passage)
    shared = asked & offered
    if shared:
        shared.update(SHAPE.intersection(find_concepts(question), offered))
    return shared


def assess(question: str, passages: list[Passage]) -> Assessment:
    """Compare every topic in the question with the passages. No passage means no evidence."""
    asked = topics(question)
    required = asked + [c for c in find_concepts(question) if c in SHAPE]
    covered = {c for p in passages for c in relevant(question, p)}
    missing = tuple(c for c in required if c not in covered)
    return Assessment(bool(asked) and not missing, missing)


def rewrite(
    question: str,
    sku: str | None,
    missing: tuple[str, ...],
    model_call: ModelCall | None = None,
    *,
    unanswered: bool = False,
) -> str | None:
    """One better query that keeps the model number and the intent, or None if there is none.

    After an unanswered first pass the recognised topics are in doubt, so the new query may name others.
    """
    if outside_policy(question):
        return None
    if model_call:
        payload = {
            "task": "Viết lại câu hỏi của khách thành một truy vấn tìm kiếm ngắn trong tài liệu cửa hàng.",
            "rules": [
                "Dùng từ ngữ của tài liệu chính sách: " + "; ".join(TERMS.values()) + ".",
                "Giữ nguyên mã sản phẩm, ý định và từ phủ định. Không trả lời câu hỏi.",
                "Một dòng, tối đa 200 ký tự. Không thêm mã sản phẩm mới.",
            ],
            "output": {"query": "string"},
            "data": {"question": question, "sku": sku},
        }
        try:
            query = _Rewrite.model_validate(model_call("rewrite_query", payload)).query
            query = query.replace(";", ",")  # Models separate search terms this way.
            if _safe_rewrite(question, sku, query, same_topics=not unanswered):
                return " ".join(query.split())
        except (ValidationError, RuntimeError):
            pass
    terms = [TERMS[c] for c in dict.fromkeys([*topics(question), *missing])]
    if not terms:
        return None
    query = " ".join([*find_skus(question), *terms])
    return query if _safe_rewrite(question, sku, query, same_topics=True) else None


def _negations(text: str) -> list[str]:
    return [
        fold(word)
        for word in words(text)
        if fold(word) in {"khong", "chua", "chang"} or word in {"đừng", "dung"}
    ]


def _safe_rewrite(question: str, sku: str | None, query: str, *, same_topics: bool) -> bool:
    original = set(find_skus(question))
    if not original <= set(find_skus(query)) <= original | {sku}:
        return False
    if not normalise(query) or len(query) > 200 or re.search(r"[\r\n.!;]", query):
        return False
    if find_instruction(query) or find_private(query) or has_live_data(query):
        return False
    if _negations(question) != _negations(query):
        return False
    if set(re.findall(r"\b\d+\b", query)) - set(re.findall(r"\b\d+\b", question)):
        return False
    if set(_QUANTITY.findall(fold(query))) - set(_QUANTITY.findall(fold(question))):
        return False
    asked = set(topics(question))
    return not same_topics or not asked or asked == set(topics(query))


def search_once(search: Search, question: str, sku: str | None) -> Research:
    scope = {sku} if sku else set(find_skus(question))
    passages = list(
        dict.fromkeys(
            p for p in search(question, sku) if in_scope(p, scope) and trusted(question, p)
        )
    )[:TOP_K]
    return Research(passages, [question], assess(question, passages))


def retry(
    search: Search,
    first: Research,
    sku: str | None,
    model_call: ModelCall | None,
    *,
    unanswered: bool = False,
) -> Research:
    """The one extra pass. `unanswered` means a reader found no answer in the first passages."""
    question = first.queries[0]
    if first.rewritten:
        return first
    missing = first.assessment.missing
    query = rewrite(question, sku, missing, model_call, unanswered=unanswered)
    if not query or normalise(query) == normalise(question):
        return first
    again = search_once(search, query, sku).passages
    if unanswered:
        # The first pass was read and rejected, so it may only fill the slots left over.
        merged = list({p.chunk_id: p for p in [*again, *first.passages]}.values())[:TOP_K]
        return Research(merged, [question, query], assess(question, merged))
    # Preserve one source per topic before filling spare slots with redundant matches.
    # An existing citation must never change its meaning on the second pass.
    by_id = {p.chunk_id: p for p in first.passages}
    fresh = [p for p in again if p.chunk_id not in by_id]
    closing = [p for p in fresh if not missing or relevant(question, p) & set(missing)]
    pool = list(dict.fromkeys([*closing, *first.passages, *fresh]))
    covered: set[str] = set()
    chosen = []
    for passage in pool:
        if new := relevant(question, passage) - covered:
            chosen.append(passage)
            covered.update(new)
    merged = list(dict.fromkeys([*chosen, *pool]))[:TOP_K]
    return Research(merged, [question, query], assess(question, merged))


def research(
    search: Search, question: str, sku: str | None, model_call: ModelCall | None = None
) -> Research:
    """First pass, evidence check, then at most one more pass."""
    first = search_once(search, question, sku)
    return first if first.assessment.enough else retry(search, first, sku, model_call)
