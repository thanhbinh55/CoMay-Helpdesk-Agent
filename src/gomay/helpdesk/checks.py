"""Check an answer by code before the customer sees it (F6, module 09).

The harness decides that a turn is done, not the model. One failed check sends the draft back with the
reason. A second failure ends in a handoff, and the wrong text is never sent. `gomay.quality.verify` of
module D plugs in through `verifier` once it accepts paraphrased claims.
"""

import json
import re
from collections.abc import Callable, Iterable
from decimal import Decimal

from gomay.contracts.quality import Claim, Draft, Failure, Verdict
from gomay.contracts.shop import OperationResult, OrderResult, SearchResult, StockResult
from gomay.harness.plugin import Plugin, Retry, RunState, Stop, StopReason
from gomay.harness.types import ToolCall
from gomay.knowledge.concepts import find_concepts
from gomay.knowledge.rules import RETURN_RULES
from gomay.knowledge.safety import TOOL_NAMES
from gomay.knowledge.text import find_skus, normalise

from .grounding import grounded, numeric_text, without_correction
from .host import Host
from .review import verdict_failures
from .tools import return_check

Verifier = Callable[..., Verdict]

REF = re.compile(r"\[([a-z][a-z0-9-]*#[1-9][0-9]*)\]")
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?!\[)|\n+|(?<=\])\s+(?=[^\[\s])")
_ORDER_ID = re.compile(r"\bGM[0-9]{4}\b", re.I)
_RECORD_ID = re.compile(r"\b(?:GD|TK|R)[0-9]+\b", re.I)
_MONEY = re.compile(
    r"(?<![\d.,])(\d{1,3}(?:[.,]\d{3})+|\d{4,})(?=\s*(?:đ|vnd|đồng|nghìn|triệu)?\b)", re.I
)
_DURATION = re.compile(r"\b(\d+)\s*(giờ|ngày|tuần|tháng|năm)\b", re.I)
_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{4}))?\b|\b(\d{4})-(\d{2})-(\d{2})\b")
_INTERNAL = (
    *TOOL_NAMES,
    "support_step",
    "load_skill",
    "harness_context",
    "[harness]",
    "system prompt",
)
_STOCK = re.compile(
    r"\b(?:khong con hang|con hang|het hang|(?:con|co san) (\d+)\b(?! (?:ngay|gio|thang|tuan|nam))|co san)\b(?! (?:khong|hay|chua|thi))"
)
_HEDGE = re.compile(r"\b(?:neu|chua|khong the|khong xac dinh|co the|khi)\b")
_DONE = {
    "refund": r"\bhoan tat (?:viec )?hoan tien\b|\b(?:da|vua) (?:\w+ ){0,2}hoan(?: lai)?\b(?! tat)|\bhoan tien (?:thanh cong|xong)\b",
    "exchange": r"\b(?:da|vua) (?:\w+ ){0,2}doi (?:hang|san pham|ban phim|kb|thanh cong|xong)|\bdoi hang (?:thanh cong|xong)\b",
    "ticket": r"\b(?:da|vua) (?:\w+ ){0,2}(?:tao|mo|lap|ghi nhan) (?:\w+ ){0,2}phieu\b|\btao phieu thanh cong\b",
}
_PROMISE = re.compile(
    r"\b(?:minh|shop|cua hang|ben minh) (?:cam ket|hua(?: se)?|se) (?:hoan|doi|gui lai tien|tra lai tien)\b|\bchac chan (?:se )?(?:duoc )?(?:hoan|doi)\b"
)
_STATUS = {
    "in_transit": r"\bdang (?:trong qua trinh |duoc )?(?:van chuyen|giao|tren duong)\b",
    "delivered": r"\b(?:da (?:duoc )?giao|giao thanh cong|da nhan hang)\b",
    "processing": r"\bdang (?:duoc )?(?:xu ly|chuan bi|dong goi)\b",
}
_PROPOSAL = re.compile(r"\b(?:da|vua) (?:lap|gui|tao) (?:mot )?(?:yeu cau|de nghi|de xuat)\b")
_HANDOFF = re.compile(
    r"\b(?:(?<!van )chuyen|ban giao|gui) (?:\w+ ){0,6}(?:nhan vien|bo phan ho tro|ho tro vien)\b"
)
# Topics whose facts must carry a source.
_POLICY = frozenset({"warranty", "refund", "exchange", "duration", "damage", "delivery"})


_ELIGIBLE = re.compile(r"\b(?:du dieu kien|van (?:doi|hoan) duoc)\b")


_STATUS_WORDS = {
    "processing": "đang xử lý, chưa gửi hàng, chưa giao thành công",
    "in_transit": "đang vận chuyển, đang giao hàng, chưa giao thành công, chưa nhận được hàng",
    "delivered": "đã giao hàng thành công",
    "exchanged": "đã đổi hàng xong",
    "refunded": "đã hoàn tiền xong",
}


def describe_facts(host: Host, orders, stocks, receipts) -> str:
    """Verified tool data in the words an answer would use."""
    words = [f"Hôm nay {host.today:%d/%m/%Y}"]
    for order in orders:
        check = return_check(order, host.session.as_of)
        paid = f"{order.paid_vnd} {order.paid_vnd:,}".replace(",", ".")
        words.append(f"Đơn {order.order_id} mã {order.sku}, đã trả {paid} đ")
        words.append(_STATUS_WORDS[order.status])
        if day := order.delivered_at:
            words.append(f"giao ngày {day.day}/{day.month}/{day.year} {day:%d/%m}")
            end = day + RETURN_RULES.window
            words.append(f"Hạn đổi đến {end:%H:%M ngày %d/%m/%Y}, còn {check['days_left']} ngày")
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
        if receipt.amount_vnd:
            paid = f"{receipt.amount_vnd} {receipt.amount_vnd:,}".replace(",", ".")
            words.append(f"đơn {receipt.order_id} đã được hoàn tiền đúng {paid} đ")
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


def _amounts(text: str) -> set[str]:
    money = _DATE.sub(" ", _RECORD_ID.sub("", _ORDER_ID.sub("", text)))
    scaled = re.compile(r"\b(\d+(?:[.,]\d+)?)\s*(k|nghìn|ngàn|triệu)\b", re.I)
    amounts = set()
    for number, unit in scaled.findall(money):
        scale = 1_000_000 if unit.lower() == "triệu" else 1_000
        amounts.add(str(int(Decimal(number.replace(",", ".")) * scale)))
    money = scaled.sub(" ", money)
    amounts.update(re.sub(r"\D", "", m) for m in _MONEY.findall(money))
    amounts.update(re.findall(r"(?<![\d.,])(\d{1,3})\s*(?:đ|vnd|đồng)\b", money, re.I))
    return amounts


def check_answer(host: Host, text: str, question: str, context: str = "") -> list[Failure]:
    """Every problem found. `context` is what the customer and earlier answers already said."""
    failures: list[Failure] = []

    def fail(rule: str, expected: str, seen: str) -> None:
        failures.append(Failure(rule=rule, expected=expected, seen=seen[:200]))

    for word in _INTERNAL:
        if word in text.lower():
            fail("internal", "không nhắc công cụ hay chỉ dẫn nội bộ", word)

    orders = [r.data for r in host.evidence if isinstance(r, OrderResult)]
    stocks = [r.data for r in host.evidence if isinstance(r, StockResult)]
    receipts = [*host.settled, *host.receipts]
    for result in host.evidence:
        if isinstance(result, OperationResult):
            receipts.extend(result.data)

    # Sources: every sentence with a reference must follow from that passage, plus verified tool data.
    data = describe_facts(host, orders, stocks, receipts)
    # A cited paragraph may span several sentences. A generic policy is not a claim about this order.
    quotes = {
        sentence
        for ref, p in host.passages.items()
        if (quote := f"{p.content} [{ref}]") in text
        for sentence in split_sentences(quote)
    }
    durations = {d[0] for d in _DURATION.finditer(data)}
    for sentence in split_sentences(text):
        if sentence in quotes:
            continue
        refs = REF.findall(sentence)
        claim = " ".join(REF.sub("", sentence).split())
        unknown = [r for r in refs if r not in host.passages]
        if unknown:
            fail("citation", "mã nguồn đã được tra trong hội thoại này", ", ".join(unknown))
        elif len(refs) > 2 or (refs and not claim):
            fail("citation", "mỗi câu có tối đa hai nguồn", sentence)
        elif refs:
            cited = [host.passages[r] for r in refs]
            if not grounded(claim, cited, question, data):
                expected = " ".join(p.content for p in cited)
                fail("grounding", f"chỉ nói điều có trong nguồn: {expected}", claim)
        else:
            durations_said = {
                d[0].lower()
                for d in _DURATION.finditer(numeric_text(without_correction(claim, question)))
            }
            topics = set(find_concepts(claim))
            if (
                durations_said
                and topics & _POLICY
                and (topics & {"warranty", "delivery"} or not durations_said <= durations)
            ):
                fail("citation", "thời hạn phải kèm mã nguồn", claim)

        order_ids = set(_ORDER_ID.findall(claim.upper()))
        for unknown_id in (
            order_ids
            - set(_ORDER_ID.findall((question + " " + context).upper()))
            - {o.order_id for o in [*orders, *receipts]}
        ):
            fail("order_data", "mã đơn đã biết", unknown_id)
        selected = [o for o in orders if not order_ids or o.order_id in order_ids]
        verified = [r for r in receipts if not order_ids or r.order_id in order_ids]
        _check_facts(host, claim, selected, stocks, verified, fail)
    return failures


def _check_facts(host, claim, orders, stocks, receipts, fail):
    folded = normalise(claim)
    ids = host.pending_ids | {id_ for r in receipts for id_ in (r.request_id, r.record_id)}
    for found in set(_RECORD_ID.findall(claim.upper())) - ids:
        fail("receipt", "mã yêu cầu hay giao dịch đã xác minh", found)
    prices = {str(o.paid_vnd) for o in orders} | {str(r.amount_vnd) for r in receipts}
    for amount in _amounts(numeric_text(claim)) - prices:
        fail("amount", "số tiền có trong kết quả tra cứu", amount)
    _check_dates(host, claim, orders, fail)
    for part in re.split(r"[,;]|\bvà\b", claim):
        _check_stock(part, stocks, fail)
    _check_status(host, folded, orders, receipts, fail)
    _check_writes(host, folded, claim, receipts, fail)


def _check_dates(host, claim, orders, fail):
    deliveries = {o.delivered_at for o in orders if o.delivered_at}
    ends = {day + RETURN_RULES.window for day in deliveries}
    dates = {host.today, *host.memory_dates, *(d.date() for d in deliveries | ends)}
    for clock in re.findall(r"\b\d{1,2}:\d{2}\b", claim):
        if clock.zfill(5) not in {
            d.strftime("%H:%M") for d in deliveries | ends | {host.session.as_of}
        }:
            fail("date", "giờ có trong kết quả tra cứu", clock)
    for m in _DATE.finditer(claim):
        day, month, year = m.groups()[:3] if m[1] else (m[6], m[5], m[4])
        before = normalise(claim[: m.start()])
        allowed = dates
        if re.search(r"\bgiao(?: luc \d+ \d+)?(?: ngay)?$", before):
            allowed = {d.date() for d in deliveries}
        elif re.search(r"\bhan (?:doi|tra)\b", before):
            allowed = {d.date() for d in ends}
        elif before.endswith("hom nay"):
            allowed = {host.today}
        if not any(
            d.day == int(day) and d.month == int(month) and (not year or d.year == int(year))
            for d in allowed
        ):
            fail("date", "ngày có trong kết quả tra cứu", m.group())


def _check_stock(claim, stocks, fail):
    folded = normalise(numeric_text(claim))
    skus = find_skus(_RECORD_ID.sub("", claim))
    counts = {s.available for s in stocks if not skus or s.sku in skus}
    for match in _STOCK.finditer(folded):
        if _HEDGE.search(folded[: match.start()]):
            continue
        valid = (
            int(match[1]) in counts
            if match[1]
            else (0 in counts if match[0] in ("het hang", "khong con hang") else any(counts))
        )
        if not valid:
            fail("stock", f"tồn đã tra {sorted(counts)}", match[0])


def _check_status(host, folded, orders, receipts, fail):
    if not host.receipts and (orders or not receipts):
        eligible = {return_check(o, host.session.as_of)["eligible"] for o in orders}
        for match in _ELIGIBLE.finditer(folded):
            before = folded[: match.start()]
            denied = bool(re.search(r"\b(?:khong|chua)(?: \w+){0,2} $", before))
            if _HEDGE.search(before) and not denied:
                continue
            if (not denied) not in eligible:
                fail("eligibility", "đúng điều kiện đã kiểm tra", match[0])
    real = {o.status for o in orders}
    for status, pattern in _STATUS.items():
        for match in re.finditer(pattern, folded):
            if (
                status not in real
                and not _HEDGE.search(folded[: match.start()])
                and not re.search(r"\btu (?:luc |ngay |khi )?$", folded[: match.start()])
            ):
                fail("order_status", "đúng trạng thái đơn đã tra", match[0])


def _check_writes(host, folded, claim, receipts, fail):
    done = {r.action for r in receipts}
    for action, pattern in _DONE.items():
        for match in re.finditer(pattern, folded):
            before = folded[max(0, match.start() - 24) : match.start()]
            hedged = re.search(r"\b(?:chua|khong|neu|khi|cho|xac nhan)\b", before)
            if (action not in done or host.write_unknown) and not hedged:
                fail("unverified_write", "có mã giao dịch đã đối soát", match.group())
    if _PROMISE.search(folded):
        fail("promise", "chỉ nêu điều kiện, không hứa kết quả", claim)
    if _PROPOSAL.search(folded) and not (host.pending_ids or receipts):
        fail("proposal", "đã lập yêu cầu trong hội thoại", claim)
    if "ma tiep nhan" in folded or (
        _HANDOFF.search(folded) and not (host.support and host.support.kind == "handoff")
    ):
        fail("handoff", "chỉ hệ thống xác nhận chuyển nhân viên", claim)


def refund_advice(host: Host, text: str) -> str:
    """Back a personal refund inquiry with fresh data, even when the model merely offers a write."""
    request_id, order_id = host.refund_inquiry
    order = next(
        (
            r.data
            for r in reversed(host.evidence)
            if isinstance(r, OrderResult) and r.data.order_id == order_id
        ),
        None,
    )
    policy = next(
        (
            p
            for r in host.evidence
            if isinstance(r, SearchResult)
            for p in r.data
            if p.chunk_id == "hoan-tien#1" and p.version == RETURN_RULES.version
        ),
        None,
    )
    pending = f"Yêu cầu đổi hàng {request_id} vẫn đang chờ duyệt."
    if not order or not policy:
        return f"Mình chưa xác minh được điều kiện hoàn tiền. {pending}"
    if (
        request_id in text
        and order_id in text
        and "[hoan-tien#1]" in text
        and _ELIGIBLE.search(normalise(text))
        and "quan ly duyet" in normalise(text)
    ):
        return text
    eligible = return_check(order, host.session.as_of)["eligible"]
    status = "đủ" if eligible else "chưa đủ"
    return (
        f"Đơn {order_id} {status} điều kiện để bạn đề nghị hoàn tiền. "
        f"{policy.content} [{policy.chunk_id}] Việc hoàn tiền cần quản lý duyệt. {pending}"
    )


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
        # A premature answer may be entirely fabricated. Collect missing evidence once,
        # before spending the one permitted wording correction on the grounded draft.
        triage = host.triage
        if (
            run.allow_tools
            and triage
            and triage.intent == "order_status"
            and triage.order_id
            and any(s.op == "read_order" and s.when == "always" for s in triage.steps)
            and not any(c.name == "get_order_status" for c in run.calls)
        ):
            run.required_reads.append(
                ToolCall(
                    f"order-{run.session.turn}",
                    "get_order_status",
                    json.dumps({"order_id": triage.order_id}),
                )
            )
            return Retry("Bỏ câu trả lời vừa rồi. Chỉ dùng trạng thái từ lần tra đơn bên dưới.")
        original = text
        if host.refund_inquiry:
            text = refund_advice(host, text)
        draft = build_draft(text, [r.call_id for r in host.evidence])
        # History identifies an order. It cannot prove a status, a price or a write.
        turn = run.session.turn
        said = " ".join(
            e.message.content
            for e in run.session.entries
            if e.message.from_customer or (e.message.role == "assistant" and e.turn < turn)
        )
        failures = check_answer(host, text, " ".join(run.questions), said)
        handoff = False
        if not failures and self.verifier:
            events = [e for e in self.events() if e.run_id == host.session.run_id]
            verdict = self.verifier(host.session, draft, host.evidence, events)
            failures = verdict_failures(verdict)
            handoff = verdict.decision == "handoff"
        if not failures and self.reviewer and (draft.claims or host.receipts):
            failures = self.reviewer(run, draft)
        decision = "pass" if not failures else "handoff" if self.rejected or handoff else "revise"
        rules = [f.rule for f in failures]
        run.session.append(
            "plugin.verdict",
            decision=decision,
            failures=[f.model_dump() for f in failures],
            draft=text,
        )
        host.trace("verifier_check", decision=decision, rules=rules)
        if not failures:
            if original != text:
                return Stop(StopReason.COMPLETED, "refund_advice", answer=text)
            return None
        if decision == "handoff":
            self.rejected += failures
            return Stop(StopReason.NEEDS_HUMAN, "unverified_answer", "; ".join(rules))
        self.rejected = failures
        run.allow_tools = False  # Only wording may change after a rejected draft.
        reasons = "; ".join(f"câu “{f.seen}” sai vì cần {f.expected}" for f in failures)
        return Retry(
            f"Câu trả lời chưa được gửi: {reasons}. Viết lại ngắn hơn: bỏ hẳn các câu vừa nêu, giữ các câu còn lại. "
            "Chỉ thay câu bị bỏ khi có thể chép sát lời văn của nguồn. Không nhắc tới việc sửa này."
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
