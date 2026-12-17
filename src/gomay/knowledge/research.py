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
from .retrieval import default_policies
from .safety import find_instruction, find_private
from .text import find_skus, fold, normalise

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
    "switch_fit": "switch SW01 5 chân lắp vừa",
    "double_type": "gõ một lần ra hai ký tự",
    "dead_key": "phím không nhận",
    "no_connect": "máy tính không nhận bàn phím",
}
# Concepts that only shape the answer. Missing one of them does not make a passage off-topic.
SHAPE = frozenset({"duration", "amount"})
_NEGATION = re.compile(r"\b(?:khong|chua|dung|chang)\b")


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
    asked = [c for c in find_concepts(question) if c not in SHAPE]
    policy = [c for c in asked if c not in SYMPTOMS]
    return policy or asked


def covers(passage: Passage) -> set[str]:
    chunk = default_policies().by_id.get(passage.chunk_id)
    return set(chunk.concepts) if chunk else set(find_concepts(passage.content))


def assess(question: str, passages: list[Passage]) -> Assessment:
    """Compare every topic in the question with the passages. No passage means no evidence."""
    covered = {c for p in passages for c in covers(p)}
    missing = tuple(c for c in topics(question) if c not in covered)
    return Assessment(bool(passages) and not missing, missing)


def rewrite(
    question: str, sku: str | None, missing: tuple[str, ...], model_call: ModelCall | None = None
) -> str | None:
    """One better query that keeps the model number and the intent, or None if there is none."""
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
            if _safe_rewrite(question, sku, query):
                return " ".join(query.split())
        except (ValidationError, RuntimeError):
            pass
    terms = [TERMS[c] for c in missing or topics(question)]
    if not terms:
        return None
    return " ".join([*find_skus(question), *terms])


def _safe_rewrite(question: str, sku: str | None, query: str) -> bool:
    same_skus = set(find_skus(query)) <= {*find_skus(question), *([sku] if sku else [])}
    # Dropping "không" would search for the opposite of what the customer asked.
    keeps_negation = not _NEGATION.search(fold(question)) or bool(_NEGATION.search(fold(query)))
    one_line = "\n" not in query.strip()
    clean = not find_instruction(query) and not find_private(query)
    return same_skus and keeps_negation and one_line and clean


def research(
    search: Search, question: str, sku: str | None, model_call: ModelCall | None = None
) -> Research:
    """First pass, evidence check, then at most one more pass."""
    passages = search(question, sku)
    assessment = assess(question, passages)
    if assessment.enough:
        return Research(passages, [question], assessment)
    query = rewrite(question, sku, assessment.missing, model_call)
    if not query or normalise(query) == normalise(question):
        return Research(passages, [question], assessment)
    again = search(query, sku)
    # Passages that close the gap lead. The rest of the first pass stays ahead of the second, because
    # it matched the customer's own words.
    closing = [p for p in again if covers(p) & set(assessment.missing)] if passages else again
    merged = list({p.chunk_id: p for p in [*closing, *passages, *again]}.values())[:3]
    return Research(merged, [question, query], assess(question, merged))
