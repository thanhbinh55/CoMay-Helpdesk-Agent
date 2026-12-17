"""Draft a policy answer whose every sentence carries a source.

`write_answer` lets the model phrase the reply, then checks each sentence against the passage it cites.
`quote_answer` copies the passages word for word and needs no model. D's verifier stays the final
gate. These checks only avoid sending it a draft that is bound to fail.
"""

import re

from pydantic import Field, ValidationError

from gomay.contracts.base import ChunkId, Contract, Text
from gomay.contracts.knowledge import Passage
from gomay.contracts.quality import Claim, Draft

from .concepts import SYMPTOMS, find_concepts
from .research import (
    SHAPE,
    Assessment,
    ModelCall,
    Research,
    Search,
    covers,
    research,
    rewrite,
    topics,
)
from .retrieval import default_policies
from .safety import find_instruction, find_private
from .text import find_skus, normalise, words

NOT_FOUND = "Mình chưa tìm thấy thông tin này trong tài liệu của cửa hàng nên chưa thể khẳng định."

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_SPELLED = {"một": "1", "hai": "2", "ba": "3", "bốn": "4", "năm": "5", "sáu": "6", "bảy": "7"}
_SPELLED_NUMBER = re.compile(
    rf"\b({'|'.join(_SPELLED)}) (?=(?:ngày|tuần|tháng|giờ|lần|đồng|triệu|nghìn)\b)", re.I
)
# A sentence about this customer's own order needs the order tool, which a policy answer never calls.
_THIS_ORDER = re.compile(
    r"\b(?:don|yeu cau|san pham|ban phim)(?: \w+){0,3} cua ban(?: \w+){0,2} "
    r"(?:dang|da|van|duoc|du|con|chua|se|bi)\b|\bban (?:(?:van|con|da|dang) )+(?:kip|du|duoc|trong)\b"
)
# Words a fluent reply may add on its own. Anything else must come from the source or the question.
_GLUE = frozenset(
    "ạ bạn bị bởi các cách cần chỉ cho có của cũng do dạ để đến đó được đúng hãy hoặc hơn khách khi "
    "không là lại mà mình mỗi một nên nếu ngoài nhé nhiên như nhưng những nữa phải qua ra rằng rất rồi "
    "sau sẽ shop tại theo thể thì trên trong trước từ tuy và vâng vẫn vào về vì với việc vòng xem áp "
    "dụng trường hợp điều kiện này kể cả".split()
)
MAX_NEW_WORDS = 2


class Sentence(Contract):
    text: Text = Field(max_length=300)
    refs: list[ChunkId] = Field(min_length=1, max_length=2)


class _Answer(Contract):
    supported: bool
    sentences: list[Sentence] = Field(max_length=3)


def select(question: str, passages: list[Passage], limit: int = 2) -> list[Passage]:
    """The best passage on topic, plus the next one only when it covers a topic the first leaves open."""
    wanted = set(topics(question))
    chosen: list[Passage] = []
    for passage in passages:
        open_topics = wanted - {c for p in chosen for c in covers(p)}
        if covers(passage) & open_topics:
            chosen.append(passage)
        if len(chosen) == limit:
            break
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
    passages = search(question, sku)
    draft = write_answer(question, passages, model_call)
    if draft.claims:
        return draft, Research(passages, [question], Assessment(True, ()))
    query = rewrite(question, sku, (), model_call)
    if not query or normalise(query) == normalise(question):
        return draft, Research(passages, [question], Assessment(False, ()))
    passages = search(query, sku)
    draft = write_answer(question, passages, model_call)
    return draft, Research(passages, [question, query], Assessment(bool(draft.claims), ()))


def write_answer(question: str, passages: list[Passage], model_call: ModelCall) -> Draft:
    """A natural reply when the model stays within its sources, otherwise the quotes.

    The model is also the judge of relevance: `supported: false` means no passage answers the question.
    """
    fallback = quote_answer(question, passages)
    if not passages:
        return fallback
    payload = {
        "task": "Trả lời khách hàng bằng tiếng Việt, xưng mình, gọi bạn, chỉ dựa vào các đoạn tài liệu.",
        "rules": [
            "Đặt supported=false và sentences=[] khi không đoạn nào trả lời đúng điều khách hỏi. Các trường hợp "
            "như vậy: hàng không phải bàn phím, cửa hàng khác, chuyện phiếm, tình trạng một đơn cụ thể, số "
            "lượng tồn kho, giá bán, phí giao hàng, địa chỉ cửa hàng.",
            "Tối đa 3 câu ngắn. Câu đầu trả lời thẳng điều khách hỏi.",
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
    if not all(grounded(s, question, sources) for s in reply.sentences):
        return fallback
    return Draft(
        message=" ".join(
            s.text.strip() + " " + " ".join(f"[{r}]" for r in s.refs) for s in reply.sentences
        ),
        claims=[Claim(claim=s.text.strip(), refs=s.refs) for s in reply.sentences],
        call_ids=[],
    )


def _title(passage: Passage) -> str:
    chunk = default_policies().by_id.get(passage.chunk_id)
    return chunk.title if chunk else passage.chunk_id.split("#")[0]


def _numbers(text: str) -> set[str]:
    text = _SPELLED_NUMBER.sub(lambda m: f"{_SPELLED[m[1].casefold()]} ", text)
    return {n.replace(".", "").replace(",", "") for n in _NUMBER.findall(text)}


def grounded(
    sentence: Sentence,
    question: str,
    sources: dict[str, Passage],
    *,
    facts: str = "",
    new_words: int = MAX_NEW_WORDS,
) -> bool:
    """Does the sentence follow from the passages it cites?

    `facts` is verified tool data in words. With it, a sentence may also speak about this customer's order.
    """
    if not set(sentence.refs) <= sources.keys() or "[" in sentence.text:
        return False
    evidence = " ".join([*(sources[r].content for r in sentence.refs), facts])
    if find_private(sentence.text) or (not facts and find_instruction(sentence.text)):
        return False
    # Numbers must come from the source. Repeating the customer's "30 ngày" would confirm it.
    if not _numbers(sentence.text) <= _numbers(evidence):
        return False
    if not set(find_skus(sentence.text)) <= {*find_skus(evidence), *find_skus(question)}:
        return False
    if not facts and _THIS_ORDER.search(normalise(sentence.text)):
        return False
    # Quoting the 7-day return window as a warranty rule has the right number and the wrong topic.
    cited = {c for r in sentence.refs for c in covers(sources[r])}
    # A fault the customer described is background and needs no source of its own.
    background = {*find_concepts(facts), *find_concepts(question, SYMPTOMS)}
    if set(find_concepts(sentence.text)) - SHAPE - cited - background:
        return False
    new = set(words(sentence.text)) - set(words(evidence)) - set(words(question)) - _GLUE
    return len(new) <= new_words
