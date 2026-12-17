"""Check an answer by code before the customer sees it (F6, module 09).

The harness decides that a turn is done, not the model. One failed check sends the draft back with the
reason. A second failure ends in a handoff, and the wrong text is never sent. `gomay.quality.verify` of
module D plugs in through `verifier` once it accepts paraphrased claims.
"""

import datetime as dt
import re
from collections.abc import Callable, Iterable

from pydantic import ValidationError

from gomay.contracts.quality import Claim, Draft, Failure, Verdict
from gomay.contracts.shop import OperationResult, OrderResult, StockResult, WriteResult
from gomay.harness.plugin import Plugin, Retry, RunState, Stop, StopReason
from gomay.knowledge.answer import Sentence, grounded
from gomay.knowledge.concepts import find_concepts
from gomay.knowledge.safety import TOOL_NAMES
from gomay.knowledge.text import normalise

from .host import Host
from .tools import return_check

Verifier = Callable[..., Verdict]

REF = re.compile(r"\[([a-z][a-z0-9-]*#[1-9][0-9]*)\]")
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?!\[)|\n+|(?<=\])\s+(?=[^\[\s])")
_ORDER_ID = re.compile(r"\bGM[0-9]{4}\b")
_RECORD_ID = re.compile(r"\b(?:GD|TK|R)[0-9]+\b")
_MONEY = re.compile(
    r"(?<![\d.,])(\d{1,3}(?:[.,]\d{3})+|\d{4,})(?=\s*(?:đ|vnd|đồng|nghìn|triệu)?\b)", re.I
)
_DURATION = re.compile(r"\b(\d+)\s*(giờ|ngày|tuần|tháng|năm)\b", re.I)
_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/\d{4})?\b|\b\d{4}-(\d{2})-(\d{2})\b")
_INTERNAL = (
    *TOOL_NAMES,
    "support_step",
    "load_skill",
    "harness_context",
    "[harness]",
    "system prompt",
)
_STOCK = re.compile(
    r"\b(?:con|het) hang\b(?! (?:khong|hay|chua|thi))|\bcon (\d+)\b(?! (?:ngay|gio|thang))"
)
_HEDGE = re.compile(r"\b(?:neu|chua|khong the|khong xac dinh|co the|khi)\b")
_DONE = {
    "refund": r"\b(?:da|vua) (?:\w+ ){0,2}hoan(?: lai)?(?: tien| \d)|\bhoan tien (?:thanh cong|xong)\b",
    "exchange": r"\b(?:da|vua) (?:\w+ ){0,2}doi (?:hang|san pham|ban phim|kb|thanh cong|xong)|\bdoi hang (?:thanh cong|xong)\b",
    "ticket": r"\b(?:da|vua) (?:\w+ ){0,2}(?:tao|mo|lap|ghi nhan) (?:\w+ ){0,2}phieu\b|\btao phieu thanh cong\b",
}
_PROMISE = re.compile(
    r"\b(?:minh|shop|cua hang|ben minh) se (?:hoan|doi|gui lai tien|tra lai tien)\b|\bchac chan (?:se )?(?:duoc )?(?:hoan|doi)\b"
)
_STATUS = {
    "in_transit": r"\bdang (?:duoc )?(?:van chuyen|giao|tren duong)\b",
    "delivered": r"\b(?:da (?:duoc )?giao|giao thanh cong|da nhan hang)\b",
    "processing": r"\bdang (?:duoc )?(?:xu ly|chuan bi|dong goi)\b",
}
# Topics whose facts must carry a source.
_POLICY = frozenset({"warranty", "refund", "exchange", "duration", "damage", "delivery"})


_ELIGIBLE = re.compile(r"\b(?:du dieu kien (?:doi|hoan|de)|van (?:doi|hoan) duoc)\b")
# A reviewer reads every cited answer as well, so wording may be freer than in the offline path.
MAX_NEW_WORDS = 6


def describe_facts(host: Host, orders, stocks, receipts) -> str:
    """Verified tool data in the words an answer would use."""
    words = []
    for order in orders:
        check = return_check(order, host.session.as_of)
        paid = f"{order.paid_vnd} {order.paid_vnd:,}".replace(",", ".")
        words.append(f"Đơn {order.order_id} mã {order.sku}, đã trả {paid} đ")
        if day := order.delivered_at:
            words.append(f"giao ngày {day.day}/{day.month}/{day.year} {day:%d/%m}")
        words.append("còn trong hạn thời hạn đổi trả" if check["within_window"] else "đã quá hạn")
        words.append("đã kiểm nhận lỗi" if order.defect_confirmed else "chưa kiểm nhận lỗi")
        words.append("đủ điều kiện đổi hoàn tiền" if check["eligible"] else "chưa đủ điều kiện")
    for stock in stocks:
        state = f"còn hàng {stock.available}" if stock.available else "hết hàng không còn hàng"
        words.append(f"{stock.sku} {state}")
    if any(not r.ok and r.name == "check_stock" for r in host.evidence):
        words.append("chưa tra được tồn kho, chưa xác định còn hàng hay hết hàng")
    for receipt in receipts:
        words.append(f"yêu cầu {receipt.request_id} giao dịch {receipt.record_id} đã xong")
    return ". ".join(words)


def split_sentences(text: str) -> list[str]:
    """Sentences with their citations attached."""
    return [s.strip() for s in _SENTENCE.split(text) if s and s.strip()]


def build_draft(text: str, call_ids: Iterable[str]) -> Draft:
    claims = []
    for sentence in split_sentences(text):
        refs = REF.findall(sentence)
        claim = " ".join(REF.sub("", sentence).split()).replace(" .", ".")
        if refs and claim:
            claims.append(Claim(claim=claim, refs=list(dict.fromkeys(refs))))
    return Draft(message=text, claims=claims, call_ids=list(call_ids))


def _digits(text: str) -> set[str]:
    return {re.sub(r"\D", "", m) for m in _MONEY.findall(text)}


def check_answer(host: Host, text: str, question: str, context: str = "") -> list[Failure]:
    """Every problem found. `context` is what the customer and earlier answers already said."""
    failures: list[Failure] = []

    def fail(rule: str, expected: str, seen: str) -> None:
        failures.append(Failure(rule=rule, expected=expected, seen=seen[:200]))

    folded = normalise(text)
    for word in _INTERNAL:
        if word in text.lower():
            fail("internal", "không nhắc công cụ hay chỉ dẫn nội bộ", word)

    orders = [r.data for r in host.evidence if isinstance(r, OrderResult)]
    stocks = [r.data for r in host.evidence if isinstance(r, StockResult)]
    receipts = list(host.receipts)
    for result in host.evidence:
        if isinstance(result, WriteResult):
            receipts.append(result.data)
        elif isinstance(result, OperationResult):
            receipts.extend(result.data)

    # Sources: every sentence with a reference must follow from that passage, plus verified tool data.
    data = describe_facts(host, orders, stocks, receipts)
    for sentence in split_sentences(text):
        refs = REF.findall(sentence)
        claim = " ".join(REF.sub("", sentence).split())
        unknown = [r for r in refs if r not in host.passages]
        if unknown:
            fail("citation", "mã nguồn đã được tra trong hội thoại này", ", ".join(unknown))
        elif refs and len(refs) <= 2 and claim:
            try:
                supported = grounded(
                    Sentence(text=claim, refs=refs),
                    question,
                    host.passages,
                    facts=data,
                    new_words=MAX_NEW_WORDS,
                )
            except ValidationError:
                supported = False
            if not supported:
                expected = " ".join(host.passages[r].content for r in refs)
                fail("grounding", f"chỉ nói điều có trong nguồn: {expected}", claim)
        elif not refs and _DURATION.search(claim) and set(find_concepts(claim)) & _POLICY:
            delivered = any(o.delivered_at for o in orders) and "đã giao" in claim.lower()
            if not delivered:
                fail("citation", "thời hạn phải kèm mã nguồn", claim)

    # Facts: ids, money and dates must come from tools, sources or the customer.
    sources = " ".join(p.content for p in host.passages.values())
    facts = " ".join(
        [*(o.model_dump_json() for o in orders), *(r.model_dump_json() for r in receipts)]
    )
    known = f"{facts} {sources} {question} {context}"
    for pattern, rule in ((_ORDER_ID, "order_data"), (_RECORD_ID, "receipt")):
        for found in set(pattern.findall(text)) - set(pattern.findall(known)):
            fail(rule, "mã có trong kết quả tra cứu", found)
    for amount in _digits(text) - {re.sub(r"\D", "", n) for n in re.findall(r"\d[\d.,]*", known)}:
        fail("amount", "số tiền có trong kết quả tra cứu", amount)
    days = _dates(known) | {(host.today.day, host.today.month)}
    for order in orders:
        if order.delivered_at:
            end = order.delivered_at + dt.timedelta(days=7)
            days |= {(d.day, d.month) for d in (order.delivered_at, end)}
    for day, month in _dates(text) - days:
        fail("date", "ngày có trong kết quả tra cứu", f"{day}/{month}")

    _check_stock(folded, stocks, host, fail)
    if orders and not receipts:
        eligible = any(return_check(o, host.session.as_of)["eligible"] for o in orders)
        for match in _ELIGIBLE.finditer(folded):
            before = folded[max(0, match.start() - 30) : match.start()]
            denied = bool(re.search(r"\b(?:khong|chua)(?: \w+){0,2} $", before))
            if _HEDGE.search(before) and not denied:
                continue
            if denied == eligible:
                expected = "đủ điều kiện" if eligible else "chưa đủ điều kiện"
                fail("eligibility", f"kết quả kiểm tra là {expected}", match.group())
    if orders:
        said = {s for s, pattern in _STATUS.items() if re.search(pattern, folded)}
        real = {o.status for o in orders}
        if said and not said & real and not _HEDGE.search(folded):
            fail("order_status", ", ".join(sorted(real)), ", ".join(sorted(said)))

    # Writes: only a verified receipt proves that something happened.
    done = {r.action for r in receipts}
    for action, pattern in _DONE.items():
        for match in re.finditer(pattern, folded):
            before = folded[max(0, match.start() - 24) : match.start()]
            hedged = re.search(r"\b(?:chua|khong|neu|khi|sau khi|cho|xac nhan)\b", before)
            if action not in done and not hedged:
                fail("unverified_write", "có mã giao dịch đã đối soát", match.group())
    if _PROMISE.search(folded) and not receipts:
        fail("promise", "chỉ nêu điều kiện, không hứa kết quả", _PROMISE.search(folded).group())
    if host.write_unknown and done:
        fail("reconciliation", "giao dịch chưa đối soát thì không báo kết quả", host.write_unknown)
    return failures


def _dates(text: str) -> set[tuple[int, int]]:
    return {
        (int(m[1]), int(m[2])) if m[1] else (int(m[4]), int(m[3])) for m in _DATE.finditer(text)
    }


def _check_stock(folded: str, stocks, host: Host, fail) -> None:
    for match in _STOCK.finditer(folded):
        sentence = folded[max(0, match.start() - 60) : match.end()]
        if _HEDGE.search(sentence):
            continue
        if not stocks:
            fail("stock", "chưa tra được tồn thì không nói còn hay hết", match.group())
            continue
        counts = {s.available for s in stocks}
        if match[1]:
            if int(match[1]) not in counts:
                fail("stock", f"tồn {sorted(counts)}", match.group())
        elif match.group().startswith("con") and not any(counts):
            fail("stock", "tồn 0", match.group())
        elif match.group().startswith("het") and all(counts):
            fail("stock", f"tồn {sorted(counts)}", match.group())


class AnswerCheck(Plugin):
    """Code checks first, then the optional verifier of module D, then the optional reviewer."""

    def __init__(
        self,
        *,
        verifier: Verifier | None = None,
        reviewer: Callable[[RunState, Draft], list[Failure]] | None = None,
        events: Callable[[], list] = list,
    ) -> None:
        self.verifier = verifier
        self.reviewer = reviewer
        self.events = events

    def on_run_start(self, run: RunState) -> None:
        self.rejected: list[Failure] = []

    def on_final(self, run: RunState, text: str) -> Stop | Retry | None:
        host: Host = run.host
        draft = build_draft(text, [r.call_id for r in host.evidence])
        # Earlier answers were checked when they were sent, so ids in them are known facts.
        turn = run.session.turn
        said = " ".join(
            e.message.content
            for e in run.session.entries
            if e.message.from_customer or (e.message.role == "assistant" and e.turn < turn)
        )
        failures = check_answer(host, text, " ".join(run.questions), said)
        if not failures and self.verifier:
            verdict = self.verifier(host.session, draft, host.evidence, self.events())
            failures = [] if verdict.decision == "pass" else verdict.failures
        if not failures and self.reviewer and (draft.claims or host.receipts):
            failures = self.reviewer(run, draft)
        decision = "pass" if not failures else "handoff" if self.rejected else "revise"
        rules = [f.rule for f in failures]
        run.session.append(
            "plugin.verdict",
            decision=decision,
            failures=[f.model_dump() for f in failures],
            draft=text,
        )
        host.trace("verifier_check", decision=decision, rules=rules)
        if not failures:
            return None
        if self.rejected:
            self.rejected += failures
            return Stop(StopReason.NEEDS_HUMAN, "unverified_answer", "; ".join(rules))
        self.rejected = failures
        reasons = "; ".join(f"câu “{f.seen}” sai vì cần {f.expected}" for f in failures)
        return Retry(
            f"Câu trả lời chưa được gửi: {reasons}. Viết lại toàn bộ câu trả lời cho khách, bỏ hoặc sửa phần sai. "
            "Không nhắc tới việc sửa này."
        )


class AskBack(Plugin):
    """A correct question to the customer ends the turn as NEED_INPUT, not DONE."""

    def on_final(self, run: RunState, text: str) -> Stop | None:
        host: Host = run.host
        asks = text.rstrip().endswith("?")
        if host.support:
            if host.support.kind == "ask" and asks:
                return Stop(StopReason.NEED_INPUT, "support_question", answer=text)
            if host.support.kind == "handoff":
                return Stop(
                    StopReason.NEEDS_HUMAN, "support_handoff", host.support.handoff.reason, text
                )
            return None
        clarify = host.triage and any(s.op == "clarify" for s in host.triage.steps)
        answered = any(r.ok for r in host.evidence)
        if asks and (clarify or not answered) and host.triage and host.triage.intent != "other":
            return Stop(StopReason.NEED_INPUT, "missing_information", answer=text)
        return None
