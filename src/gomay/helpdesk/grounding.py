"""Does a sentence follow from the passages it cites, plus data the tools verified this turn?

`knowledge.answer` accepts little beyond the source's own wording, because nothing reads its drafts
afterwards. Here a reviewer follows, and answers mix policy with order data, so this check is about
what must never slip through: numbers, models, topics and invented procedure.
"""

import re

from gomay.contracts.knowledge import Passage
from gomay.knowledge.concepts import SYMPTOMS, find_concepts
from gomay.knowledge.research import SHAPE, covers
from gomay.knowledge.safety import find_private
from gomay.knowledge.text import find_skus, words

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_SPELLED = {
    "một": "1",
    "hai": "2",
    "ba": "3",
    "bốn": "4",
    "năm": "5",
    "sáu": "6",
    "bảy": "7",
    "tám": "8",
    "chín": "9",
    "mười": "10",
}
_SPELLED.update({f"mười {word}": str(10 + int(n)) for word, n in _SPELLED.items() if int(n) < 10})
_SPELLED.update(
    {f"{word} mươi": str(10 * int(n)) for word, n in _SPELLED.items() if 2 <= int(n) < 10}
)
_CORRECTION = re.compile(r"\bkhông (?:phải|đúng là) (\d+)(?: (?:ngày|tháng|tuần|giờ))?\b", re.I)
_DURATION = re.compile(r"\b\d+ (?:ngày|tháng|tuần|giờ|năm)\b", re.I)
_SPELLED_NUMBER = re.compile(
    rf"\b({'|'.join(sorted(_SPELLED, key=len, reverse=True))}) (?=(?:ngày|tuần|tháng|giờ|lần|đồng|triệu|chiếc|cái|sản phẩm)\b)",
    re.I,
)
# Words a fluent reply may add on its own. Anything else must come from the evidence or the question.
_GLUE = frozenset(
    "ạ bạn bị bởi các cách cần chỉ cho có của cũng do dạ để đến đó được đúng hãy hoặc hơn khách khi "
    "không là lại mà mình mỗi một nên nếu ngoài nhé nhiên như nhưng những nữa phải qua ra rằng rất rồi "
    "sau sẽ shop tại theo thể thì trên trong trước từ tuy và vâng vẫn vào về vì với việc vòng xem áp "
    "dụng trường hợp điều kiện này kể cả".split()
)
MAX_NEW_WORDS = 6


def numeric_text(text: str) -> str:
    return _SPELLED_NUMBER.sub(lambda m: f"{_SPELLED[m[1].casefold()]} ", text)


def numbers(text: str) -> set[str]:
    text = numeric_text(text)
    return {n.replace(".", "").replace(",", "") for n in _NUMBER.findall(text)}


# "Bạn cho biết đã mua được 10 ngày" repeats the customer and confirms nothing.
_ATTRIBUTED = re.compile(
    r"\bbạn (?:có )?(?:nói|cho biết|kể|báo)[^.,;\d]{0,40}(\d+) (?:ngày|tháng|tuần|giờ|năm)\b", re.I
)


def without_correction(claim: str, question: str) -> str:
    """The customer's own number may be denied or attributed to them, and used in no other way."""
    said = numbers(question)
    for pattern in (_CORRECTION, _ATTRIBUTED):
        claim = pattern.sub(lambda m: "" if m[1] in said else m[0], claim)
    return claim


def grounded(claim: str, sources: list[Passage], question: str, facts: str) -> bool:
    evidence = " ".join([*(p.content for p in sources), facts])
    if find_private(claim):
        return False
    if any(claim.rstrip(".") in p.content for p in sources):
        return True
    claim = numeric_text(without_correction(claim, question))
    # Numbers come from evidence only. Repeating the customer's "30 ngày" would confirm it.
    if not numbers(claim) <= numbers(evidence):
        return False
    if not set(find_skus(claim)) <= {*find_skus(evidence), *find_skus(question)}:
        return False
    # Quoting the 7-day return window as a warranty rule has the right number and the wrong topic.
    # A fault the customer described is background and needs no source of its own.
    cited = {c for p in sources for c in covers(p)}
    background = {*find_concepts(facts), *find_concepts(question, SYMPTOMS)}
    if set(find_concepts(claim)) - SHAPE - cited - background:
        return False
    for topic in {"warranty", "exchange", "delivery"}.intersection(find_concepts(claim)):
        matching = [p for p in sources if topic in covers(p)]
        durations = {d.lower() for p in matching for d in _DURATION.findall(p.content)}
        if topic == "exchange":
            durations.update(_DURATION.findall(facts))
        if any(d.lower() not in durations for d in _DURATION.findall(claim)):
            return False
    new = set(words(claim)) - set(words(evidence)) - set(words(question)) - _GLUE
    return len(new) <= MAX_NEW_WORDS
