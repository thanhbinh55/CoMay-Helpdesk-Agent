"""Draft a policy answer whose every sentence carries a source.

`write_answer` lets the model phrase the reply, then checks each sentence against the passage it cites.
`quote_answer` copies the passages word for word and needs no model. D's verifier stays the final
gate. These checks only avoid sending it a draft that is bound to fail.
"""

import re

from pydantic import Field, StrictBool, ValidationError

from gomay.contracts.base import ChunkId, Contract, Text
from gomay.contracts.knowledge import Passage
from gomay.contracts.quality import Claim, Draft

from .concepts import find_concepts
from .research import (
    SHAPE,
    Assessment,
    ModelCall,
    Research,
    Search,
    covers,
    outside_policy,
    relevant,
    research,
    retry,
    search_once,
    topics,
    trusted,
)
from .retrieval import default_policies
from .text import normalise, words

NOT_FOUND = "Mình chưa tìm thấy thông tin này trong tài liệu của cửa hàng nên chưa thể khẳng định."

# Compare claims in order. A bag of words loses "before", "after" and which condition
# a negation modifies. Only these interchangeable forms may differ from the cited text.
_EQUIVALENTS = (
    (r"^(?:dạ |vâng )+", ""),
    (r"(?: nhé| ạ| nha)+$", ""),
    (r"\bshop\b", "cửa hàng"),
    (r"\btrong vòng\b", "trong"),
    (r"\bkể từ (?:khi|lúc)\b", "từ lúc"),
    (r"\bkể từ ngày\b", "từ ngày"),
    (r"\bđổi (?:trả|hàng)\b", "đổi"),
    (r"^bạn (?:cần|phải) gửi yêu cầu đổi\b", "yêu cầu được gửi"),
    (r"^yêu cầu đổi (?:cần |phải )?được gửi\b", "yêu cầu được gửi"),
    (r"\bcửa hàng cần\b", "cửa hàng phải"),
    (r"\bdự kiến (?:là|từ)\b", "dự kiến"),
    (r"\bmười hai tháng\b", "12 tháng"),
    (r"\bbảy ngày\b", "7 ngày"),
    (r"\bhai đến bốn ngày\b", "2 đến 4 ngày"),
)


class _Sentence(Contract):
    text: Text = Field(max_length=300)
    refs: list[ChunkId] = Field(min_length=1, max_length=2)


_WARRANTY = frozenset({"warranty", "damage"})
_RETURNS = frozenset({"exchange", "refund", "same_sku", "defect_check", "out_of_stock"})


class _Answer(Contract):
    supported: StrictBool
    sentences: list[_Sentence] = Field(max_length=3)


def select(question: str, passages: list[Passage], limit: int = 2) -> list[Passage]:
    """The best passage on topic, plus the next one only when it covers a topic the first leaves open."""
    pending = set(topics(question)) | SHAPE.intersection(find_concepts(question))
    offers = [(p, relevant(question, p)) for p in passages]
    chosen: list[Passage] = []
    while offers and pending and len(chosen) < limit:
        best, covered = max(offers, key=lambda pair: len(pair[1] & pending))
        adds = covered & pending
        if not adds or (pending & SHAPE and not adds & SHAPE):
            break
        chosen.append(best)
        pending -= adds
    return chosen


def quote_answer(question: str, passages: list[Passage]) -> Draft:
    """Without a model there is no judge of meaning, so only a recognised topic earns an answer."""
    chosen = select(question, passages)
    if not chosen:
        return Draft(message=NOT_FOUND, claims=[], call_ids=[])
    return Draft(
        message=" ".join(f"{p.content} [{p.chunk_id}]" for p in chosen),
        claims=[Claim(claim=p.content, refs=[p.chunk_id]) for p in chosen],
        call_ids=[],
    )


def answer(
    search: Search, question: str, sku: str | None, model_call: ModelCall | None = None
) -> tuple[Draft, Research]:
    """Search, judge the evidence, rewrite once, then answer or say that the documents do not cover it."""
    if model_call is None:
        found = research(search, question, sku)
        return quote_answer(question, found.passages), found
    found = search_once(search, question, sku)
    draft = write_answer(question, found.passages, model_call)
    if not draft.claims or found.assessment.missing:
        found = retry(search, found, sku, model_call, unanswered=not draft.claims)
        if found.rewritten:
            draft = write_answer(question, found.passages, model_call)
    missing = found.assessment.missing
    return draft, Research(
        found.passages, found.queries, Assessment(bool(draft.claims) and not missing, missing)
    )


def write_answer(question: str, passages: list[Passage], model_call: ModelCall) -> Draft:
    """A natural reply when the model stays within its sources, otherwise the quotes.

    The model is also the judge of relevance: `supported: false` means no passage answers the question.
    """
    passages = [p for p in passages if trusted(question, p)]
    fallback = quote_answer(question, passages)
    if not passages or outside_policy(question):
        return fallback
    payload = {
        "task": "Trả lời khách hàng bằng tiếng Việt, xưng mình, gọi bạn, chỉ dựa vào các đoạn tài liệu.",
        "rules": [
            "Đặt supported=false và sentences=[] khi không đoạn nào trả lời đúng điều khách hỏi. Các trường hợp "
            "như vậy: hàng không phải bàn phím, cửa hàng khác, chuyện phiếm, tình trạng một đơn cụ thể, số "
            "lượng tồn kho, giá bán, phí giao hàng, địa chỉ cửa hàng.",
            "Tối đa 3 câu ngắn. Mỗi câu dựa trên một đoạn và giữ sát lời văn nguồn.",
            "Mỗi câu ghi `refs` là id đoạn chứng minh câu đó. Không viết mã nguồn trong `text`.",
            "Giữ nguyên con số, điều kiện và từ phủ định của tài liệu. Không thêm quy trình hay thông tin khác.",
            "Mỗi đoạn chỉ nói về chủ đề ghi ở `topic`. Không áp dụng thời hạn đổi trả cho bảo hành.",
            "Dừng khi đã trả lời xong câu hỏi. Không kể thêm điều khách không hỏi.",
            "Không nói về trạng thái đơn hay yêu cầu của khách này, không hứa đổi hàng hay hoàn tiền.",
            "Nếu tài liệu không đủ để kết luận cho trường hợp của khách, chỉ nêu điều kiện áp dụng.",
        ],
        "output": {"supported": "boolean", "sentences": [{"text": "string", "refs": ["id"]}]},
        "data": {
            "question": question,
            "passages": [
                {"id": p.chunk_id, "topic": _title(p), "text": p.content} for p in passages
            ],
        },
    }
    try:
        reply = _Answer.model_validate(model_call("write_answer", payload))
    except (ValidationError, RuntimeError):
        return fallback
    if not reply.supported or not reply.sentences:
        return Draft(message=NOT_FOUND, claims=[], call_ids=[])
    sources = {p.chunk_id: p for p in passages}
    claims = _claims(reply.sentences, question, sources)
    if not claims:
        return fallback
    # A two-part question keeps both parts: quote a passage for a topic the reply left out.
    covered = {t for c in claims for ref in c.refs for t in relevant(question, sources[ref])}
    if covered:
        for passage in select(question, passages):
            if relevant(question, passage) - covered - SHAPE:
                claims.append(Claim(claim=passage.content, refs=[passage.chunk_id]))
    return Draft(
        message=" ".join(f"{c.claim} {' '.join(f'[{r}]' for r in c.refs)}" for c in claims),
        claims=claims,
        call_ids=[],
    )


def _claims(sentences: list[_Sentence], question: str, sources: dict[str, Passage]) -> list[Claim]:
    """Keep verified wording. Where the wording is not verified, quote the passage it cites instead.

    The model judged that passage relevant and the quote is approved text, so the customer still gets an
    answer without an unproven sentence.
    """
    claims: dict[str, Claim] = {}
    for sentence in sentences:
        text = sentence.text.strip()
        if _grounded(sentence, question, sources):
            claims[text] = Claim(claim=text, refs=sentence.refs)
            continue
        for ref in sentence.refs:
            if ref not in sources:
                return []  # An invented source discredits the whole reply.
            if _other_subject(question, sources[ref]):
                continue  # Right number, wrong subject.
            quote = sources[ref].content
            claims.setdefault(quote, Claim(claim=quote, refs=[ref]))
    return list(claims.values())


def _other_subject(question: str, passage: Passage) -> bool:
    """Warranty and returns have similar rules with different numbers. One never answers for the other.

    Elsewhere the model's reading beats a keyword list, which cannot know every way to ask.
    """
    asked, offered = set(topics(question)), covers(passage)
    about_warranty, about_returns = asked & _WARRANTY, asked & _RETURNS
    if about_warranty and not about_returns:
        return bool(offered & _RETURNS) and not offered & _WARRANTY
    if about_returns and not about_warranty:
        return bool(offered & _WARRANTY) and not offered & _RETURNS
    return False


def _title(passage: Passage) -> str:
    chunk = default_policies().by_id.get(passage.chunk_id)
    return chunk.title if chunk else passage.chunk_id.split("#")[0]


def _wording(text: str) -> str:
    text = " ".join(words(text))
    for pattern, replacement in _EQUIVALENTS:
        text = re.sub(pattern, replacement, text)
    return text


def _grounded(sentence: _Sentence, question: str, sources: dict[str, Passage]) -> bool:
    if len(sentence.refs) != 1 or not (source := sources.get(sentence.refs[0])):
        return False
    shared = relevant(question, source)
    if find_concepts(question) and not shared:
        return False
    if SHAPE.intersection(find_concepts(question)) - shared:
        return False
    text = sentence.text.strip()
    if text == source.content:
        return True
    if not text or re.search(r"[^\w\s,!.]|[.!]\s*\S", text):
        return False
    claim = _wording(text)
    if claim == _wording(source.content):
        return True
    # Each disjunct is independently excluded. Keep the negation and the subject in full.
    prefix, _, exclusions = source.content.partition("không áp dụng cho bàn phím bị ")
    for item in re.split(", | hoặc ", exclusions):
        if not item or ("damage" in shared and normalise(item) not in normalise(question)):
            continue
        if claim == _wording(f"{prefix}không áp dụng cho bàn phím bị {item}"):
            return True
    return False
