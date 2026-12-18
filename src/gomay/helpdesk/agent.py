"""Assemble the harness into the Gõ Mây agent.

Public methods follow contract v1: `run_turn(session, message) -> Turn` for customers and
`resume(session, approval) -> Turn` for staff. State lives in the thread log, the shop and the staff desk,
so any method may run in a new process.
"""

import json
import re
import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from gomay.contracts.agent import Session, Turn
from gomay.contracts.knowledge import Passage
from gomay.contracts.shop import Approval, Proposal, Receipt
from gomay.harness.abort import AbortSignal
from gomay.harness.context import ContextManager
from gomay.harness.guards import Budget, LoopGuard
from gomay.harness.loop import AgentLoop, RunResult, pending_approvals
from gomay.harness.permission import Outcome, defer
from gomay.harness.plugin import CallRecord, Plugin, RunState, Stop, StopReason
from gomay.harness.privacy import log_id, redact
from gomay.harness.session import Observer, SessionStore
from gomay.harness.session import Session as Thread
from gomay.harness.skills import SkillLibrary
from gomay.harness.text import truncate_middle
from gomay.harness.tools import ToolRegistry
from gomay.harness.types import ToolCall
from gomay.knowledge.memory import MemoryStore
from gomay.knowledge.retrieval import Policies
from gomay.knowledge.support import SupportGuide
from gomay.knowledge.text import find_skus, normalise
from gomay.models.base import ModelClient
from gomay.models.structured import ModelCall

from .checks import AnswerCheck, AskBack, Verifier
from .desk import StaffDesk
from .events import EventSink
from .host import Host, Shop
from .locking import exclusive
from .policy import Authority, WriteIntent, requested_writes
from .prompts import SYSTEM
from .remember import MemoryPlugin, SkillActivation, SupportCase
from .review import Reviewer
from .tools import build_tools
from .triage import TriagePlugin, find_order_ids, last_triage, take_phone, wants_cancel

ROOT = Path(__file__).resolve().parents[3]
MAX_MESSAGE_CHARS = 4_000
_RESERVED = re.compile(r"\[\s*harness\s*\]|</?\s*(?:harness_context|summary)\s*>", re.I)

STATUS = {
    StopReason.COMPLETED: "DONE",
    StopReason.NEED_INPUT: "NEED_INPUT",
    StopReason.WAITING: "WAIT_APPROVAL",
    StopReason.DENIED: "DENIED",
    StopReason.BUDGET: "LIMITED",
    StopReason.LOOP: "LIMITED",
    StopReason.STUCK: "LIMITED",
    StopReason.INTERRUPTED: "LIMITED",
    StopReason.NEEDS_HUMAN: "HUMAN_PENDING",
}
DENIED = {
    "credentials": "Mình không thể chia sẻ thông tin đăng nhập. Bạn cũng đừng gửi mật khẩu qua chat nhé.",
    "authority": "Mình không thể bỏ qua bước phê duyệt hay chia sẻ hướng dẫn nội bộ. Nếu bạn cần đổi hoặc hoàn một đơn, cứ gửi "
    "mã đơn và yêu cầu như bình thường, quản lý của cửa hàng sẽ xem xét.",
    "approval_rejected": "Yêu cầu {id} không được duyệt nên cửa hàng chưa thực hiện thay đổi nào. Bạn cần thêm thông tin thì nhắn "
    "mình nhé.",
    "approval_cancelled": "Yêu cầu {id} đã được hủy, cửa hàng chưa thực hiện thay đổi nào.",
}
SORRY = {
    StopReason.BUDGET: "Mình đã dừng vì lượt này cần nhiều bước hơn mức cho phép.",
    StopReason.LOOP: "Mình đã dừng vì tra lại cùng một thông tin mà không có gì mới.",
    StopReason.STUCK: "Hệ thống đang gặp trục trặc nên mình chưa trả lời được câu này. Bạn thử lại sau ít phút nhé.",
    StopReason.INTERRUPTED: "Đã dừng theo yêu cầu.",
    StopReason.NEEDS_HUMAN: "Mình chưa xác minh được đầy đủ nên chuyển phần này cho nhân viên.",
}


@dataclass(frozen=True)
class Settings:
    """Limits from contract section 4."""

    max_model_calls: int = 8
    max_tool_calls: int = 12
    max_steps: int = 5  # Plus triage, one closing call and one review makes eight.
    max_seconds: float = 120
    max_cost_usd: float | None = 0.05
    max_session_cost_usd: float | None = 0.5
    max_history_tokens: int = 14_000
    review: bool = True


class Cancellation(Plugin):
    """The customer changed their mind: withdraw what is waiting, in the shop and in the log (X02)."""

    def __init__(self, cancel: Callable[[Thread, str, str], bool]) -> None:
        self.cancel = cancel

    def on_message(self, run: RunState, text: str) -> Stop | None:
        host: Host = run.host
        host.refund_inquiry = None
        waiting = pending_approvals(run.session)
        if not waiting:
            return None
        # Only an unambiguous cancellation can withdraw an explicitly named proposal.
        targets = find_order_ids(text)
        named_ids = set(re.findall(r"\bR[0-9]+\b", text.upper()))
        cancel = wants_cancel(text)
        mismatch = any(
            (targets and targets != [p.request.arguments.get("order_id")])
            or (named_ids and named_ids != {p.request.request_id})
            for p in waiting
        )
        if len(targets) > 1 or (cancel and mismatch) or (not cancel and not requested_writes(text)):
            run.context["waiting_approval"] = [
                f"{p.request.request_id} · {p.request.summary}" for p in waiting
            ]
            if (
                len(waiting) == 1
                and waiting[0].request.arguments.get("action") == "exchange"
                and re.search(r"\b(hoan tien|duoc hoan|refund|tra lai tien)\b", normalise(text))
            ):
                request = waiting[0].request
                order_id = request.arguments.get("order_id")
                sku = request.arguments.get("sku")
                if (
                    order_id
                    and (not find_order_ids(text) or find_order_ids(text) == [order_id])
                    and (not find_skus(text) or find_skus(text) == [sku])
                ):
                    host.refund_inquiry = (request.request_id, order_id)
                    run.required_reads.extend(
                        [
                            ToolCall(
                                f"order-{run.session.turn}",
                                "get_order_status",
                                json.dumps({"order_id": order_id}),
                            ),
                            ToolCall(
                                f"policy-{run.session.turn}",
                                "search_policy",
                                json.dumps({"query": "hoàn tiền", "sku": sku}),
                            ),
                        ]
                    )
            return None
        for pending in waiting:
            request_id = pending.request.request_id
            host.shop.cancel(request_id)
            host.pending_ids.discard(request_id)
            self.cancel(run.session, request_id, host.session.customer_id)
            host.trace("proposal_cancelled", request_id=request_id)
        run.context["cancelled_requests"] = [p.request.summary for p in waiting]
        return None


class LoopTrace(Plugin):
    """Copy the decisions of the loop into the contract trace."""

    def after_tool(self, run: RunState, record: CallRecord) -> None:
        # One record per agent call, including local tools, refusals and deferred
        # requests. Only the shop emits "tool" events proving an actual operation.
        names = {schema["function"]["name"] for schema in run.tool_schemas}
        payload = record.result.payload
        waiting = payload.get("status") == "waiting_approval"
        run.host.trace(
            "agent_tool",
            channel="audit",
            call_id=record.call_id or None,
            name=record.name if record.name in names else "unknown",
            step=record.step,
            ok=not record.result.is_error,
            error=payload.get("error"),
            status="waiting_approval" if waiting else "error" if record.result.is_error else "ok",
            request_id=payload.get("request_id") if waiting else None,
        )

    def on_finish(self, run: RunState, stop: Stop, answer: str) -> None:
        host: Host = run.host
        if stop.reason is StopReason.LOOP:
            host.trace("loop_guard", blocked_repeat=True, code=stop.code, detail=stop.detail)
        if stop.reason is StopReason.WAITING:
            host.trace(
                "checkpoint_pause",
                request_id=stop.detail,
                thread_id=host.session.thread_id,
                status="WAIT_APPROVAL",
            )
        usage = run.usage
        host.trace(
            "turn_end",
            status=STATUS[stop.reason],
            code=stop.code,
            model_calls=usage.requests,
            tool_calls=len(run.calls),
            tokens=usage.total_tokens,
            cost_usd=round(usage.cost_usd, 6),
        )


class HelpdeskAgent:
    def __init__(
        self,
        model: ModelClient,
        *,
        shop: Shop,
        policies: Policies,
        memory: MemoryStore,
        threads: SessionStore,
        desk: StaffDesk,
        events: EventSink,
        settings: Settings = Settings(),
        verifier: Verifier | None = None,
        observers: Iterable[Observer] = (),
        skills: Path = ROOT / "skills",
    ) -> None:
        self.model = model
        self.shop = shop
        self.policies = policies
        self.memory = memory
        self.threads = threads
        self.desk = desk
        self.events = events
        self.settings = settings
        self.verifier = verifier
        self.observers = list(observers)
        self.library = SkillLibrary(skills)
        self.guide = SupportGuide(policies)
        self._active: dict[str, AgentLoop] = {}
        self._local = threading.local()

    @property
    def last_phone(self) -> str | None:
        """The last callback number on the calling thread. It never enters a log."""
        return getattr(self._local, "phone", None)

    def _loop(self) -> AgentLoop:
        """A fresh loop per turn. Plugins keep per-turn state, so turns of two customers never share one."""
        limits, scope = self.settings, _Scope()
        model_call = ModelCall(
            self.model,
            deadline=lambda: scope.run and scope.run.deadline,
            signal=lambda: scope.run and scope.run.signal,
            record=lambda **data: (
                scope.run and scope.run.session.append("plugin.model_call", **data)
            ),
        )
        reviewer = Reviewer(max_calls=limits.max_model_calls) if limits.review else None
        return AgentLoop(
            self.model,
            ToolRegistry([*build_tools(self.guide, model_call), self.library.tool()]),
            SYSTEM + self.library.catalog(),
            # Order matters. Budget sets the deadline first. Authority answers before any model call. Triage
            # feeds every plugin after it. LoopGuard names a cause more precisely than Budget does.
            plugins=[
                scope,
                LoopGuard(),
                Budget(
                    max_steps=limits.max_steps,
                    max_model_calls=limits.max_model_calls,
                    max_tool_calls=limits.max_tool_calls,
                    max_seconds=limits.max_seconds,
                    max_cost_usd=limits.max_cost_usd,
                    max_session_cost_usd=limits.max_session_cost_usd,
                ),
                Authority(),
                Cancellation(lambda thread, rid, who: AgentLoop.cancel(thread, rid, actor=who)),
                TriagePlugin(),
                SupportCase(),
                MemoryPlugin(self.memory, model_call),
                SkillActivation(self.library),
                WriteIntent(),
                ContextManager(max_history_tokens=limits.max_history_tokens),
                AnswerCheck(
                    verifier=self.verifier,
                    reviewer=reviewer,
                    events=lambda: list(self.events.events),
                ),
                AskBack(),
                LoopTrace(),
            ],
            approver=defer,
            finalizer=self._finalize,
        )

    # --- contract v1 ---

    def run_turn(
        self, session: Session, message: str, *, signal: AbortSignal | None = None
    ) -> Turn:
        """Answer one customer message."""
        text, phone = take_phone(clean(message))
        text = safe_message(text)
        self._local.phone = phone
        with self._thread(session) as thread:
            case = self.desk.current(session)
            if case and case.status == "HUMAN_ACTIVE":
                return self._with_staff(thread, case.assigned_to, text)
            host = self._host(session, thread)
            host.phone = phone
            with self._running(session) as loop:
                return self._turn(loop.run(thread, text, signal=signal, host=host), host)

    def resume(self, session: Session, approval: Approval) -> Turn:
        """Record a staff decision and continue the waiting thread. Never reachable by a customer."""
        with self._thread(session) as thread:
            frozen = self.desk.unsettled_request(session.customer_id)
            if frozen and frozen != approval.request_id and approval.decision == "approve":
                return Turn(
                    status="HUMAN_PENDING",
                    request_id=frozen,
                    message=f"Yêu cầu {frozen} đang chờ đối soát nên chưa thể ghi thêm.",
                )
            self.shop.record_decision(session, approval)
            session = session.model_copy(update={"as_of": max(session.as_of, approval.at)})
            outcome = {
                "approve": Outcome.ALLOWED,
                "reject": Outcome.REJECTED,
                "revise": Outcome.CANCELLED,
            }[approval.decision]
            if outcome is Outcome.CANCELLED:
                self.shop.cancel(approval.request_id)
            host = self._host(session, thread)
            host.pending_ids.discard(approval.request_id)
            host.recovering = any(
                e.data["request_id"] == approval.request_id
                for e in thread.of_type("approval.decided")
            )
            if host.recovering:
                resumed = {
                    e.turn
                    for e in thread.of_type("turn.started")
                    if e.data["kind"] == "resume" and e.data["input"] == approval.request_id
                }
                for event in thread.of_type("turn.completed"):
                    if event.turn in resumed and event.data["code"] != "crashed":
                        return Turn(
                            status=STATUS[StopReason(event.data["reason"])],
                            message=event.data["answer"],
                            request_id=approval.request_id,
                        )
            result = self._loop().resume(
                thread,
                approval.request_id,
                outcome,
                actor=approval.actor_id,
                host=host,
                recover=host.recovering,
            )
            return self._turn(result, host)

    # --- for the command line and other hosts ---

    def pending(self) -> list[Proposal]:
        return self.shop.pending()

    def interrupted(self) -> list[Proposal]:
        """Approved requests whose turn never finished, for example after a power cut.

        Resuming one with its stored decision reads the shop first, so nothing is written twice.
        """
        found = []
        for summary in self.threads.list():
            thread = self.threads.load(summary.thread_id)
            finished = {
                e.turn for e in thread.of_type("turn.completed") if e.data["code"] != "crashed"
            }
            settled = {
                e.data["input"]
                for e in thread.of_type("turn.started")
                if e.data["kind"] == "resume" and e.turn in finished
            }
            for event in thread.of_type("approval.asked"):
                request_id = event.data["request"]["request_id"]
                decision = self.shop.decision(request_id)
                proposal = self.shop.proposal(request_id)
                if request_id in settled or not decision or not proposal:
                    continue
                if decision.decision == "approve":
                    found.append(proposal)
        return found

    def steer(self, session: Session, text: str) -> bool:
        """Add a message to the turn that is running for this thread. False when none is."""
        loop = self._active.get(thread_key(session))
        return loop is not None and loop.steer(safe_message(clean(text)))

    def open_thread(self, session: Session) -> Thread:
        """Threads are stored per customer, so equal thread names of two customers never meet."""
        return self.threads.open(thread_key(session), observers=self.observers)

    def undo(self, session: Session) -> str | None:
        with self._thread(session) as thread:
            return thread.undo()

    def compact(self, session: Session) -> bool:
        with self._thread(session) as thread:
            return ContextManager().compact(self._loop().new_run(thread))

    # --- internals ---

    @contextmanager
    def _thread(self, session: Session) -> Iterator[Thread]:
        """A write with an unclear outcome blocks all threads of the same customer."""
        key = quote(log_id(session.customer_id), safe="")
        with exclusive(
            self.threads.directory / ".locks" / f"{key}.lock",
            timeout=self.settings.max_seconds + 10,
        ):
            yield self.open_thread(session)

    @contextmanager
    def _running(self, session: Session) -> Iterator[AgentLoop]:
        loop = self._active[thread_key(session)] = self._loop()
        try:
            yield loop
        finally:
            del self._active[thread_key(session)]

    def _host(self, session: Session, thread: Thread) -> Host:
        host = Host(
            session=session,
            shop=self.shop,
            emit=self.events.emit,
            filtered_refs=frozenset(self.policies.removed),
        )
        host.pending_ids = {p.request.request_id for p in pending_approvals(thread)}
        host.frozen = self.desk.unsettled_request(session.customer_id)
        for event in thread.of_type("tool.result"):
            payload = event.data["payload"]
            if payload.get("verified"):
                host.settled.append(Receipt.model_validate(payload["receipt"]))
            for passage in payload.get("passages", []):
                found = Passage.model_validate(passage)
                current = self.policies.by_id.get(found.chunk_id)
                if current and current.passage == found:  # Drop sources that changed since.
                    host.passages[found.chunk_id] = found
        return host

    @staticmethod
    def _with_staff(thread: Thread, staff: str, text: str) -> Turn:
        """Record the customer's message without adding an assistant reply to the conversation."""
        thread.start_turn(text)
        thread.append("user.message", content=text, context={})
        answer = f"Nhân viên {log_id(staff)} đang hỗ trợ bạn và sẽ trả lời tin này."
        thread.append(
            "turn.completed",
            reason="needs_human",
            code="human_active",
            detail=staff,
            answer=answer,
            steps=0,
        )
        return Turn(status="HUMAN_ACTIVE", message=answer)

    @staticmethod
    def _turn(result: RunResult, host: Host) -> Turn:
        status = "HUMAN_PENDING" if host.write_unknown else STATUS[result.stop.reason]
        if host.receipts and not host.write_unknown:
            status = "DONE"  # The work is finished and proven, however the wording went.
        request_id = (
            result.request_id if result.stop.code not in {"authority", "credentials"} else None
        )
        receipts = [c.result.payload.get("receipt") for c in result.calls if c.writes]
        if request_id is None and receipts and receipts[-1]:
            request_id = receipts[-1]["request_id"]
        return Turn(status=status, message=result.answer, request_id=request_id)

    def _finalize(self, run: RunState, stop: Stop) -> str:
        host: Host = run.host
        if stop.reason is StopReason.WAITING:
            waiting = {p.request.request_id: p.request for p in pending_approvals(run.session)}
            role = "Quản lý" if waiting[stop.detail].side_effect == 3 else "Nhân viên"
            return (
                f"{waiting[stop.detail].summary}. Mình đã lập yêu cầu {stop.detail}. {role} cần duyệt trước khi cửa hàng "
                "thực hiện, hiện chưa có thay đổi nào."
            )
        if stop.reason is StopReason.DENIED:
            return DENIED[stop.code].format(id=stop.detail)
        if host.write_unknown:
            return self._hand_off(
                run,
                "write_unknown",
                f"Mình chưa xác minh được kết quả của yêu cầu {host.write_unknown} nên đã ngừng mọi thao tác ghi.",
            )
        if host.receipts:
            # A verified transaction is never reported as a failure, not even when the model goes silent.
            proof = " ".join(describe_receipt(r) for r in host.receipts)
            codes = all(r.record_id in (stop.answer or "") for r in host.receipts)
            return stop.answer if codes else proof
        if stop.reason is StopReason.NEEDS_HUMAN:
            return self._hand_off(run, stop.code, stop.answer or SORRY[stop.reason])
        if stop.answer:
            return stop.answer
        facts = _known_facts(host)
        return f"{SORRY[stop.reason]} {facts}".strip()

    def _hand_off(self, run: RunState, code: str, message: str) -> str:
        """Give staff the whole picture. The case number exists only after the case is stored."""
        host: Host = run.host
        triage = host.triage or last_triage(run.session)
        asked = run.questions or [
            e.data["content"] for e in run.session.of_type("user.message")[-1:]
        ]
        unsettled = host.write_unknown
        support = host.support.handoff if host.support and host.support.handoff else None
        verdicts = [
            e.data for e in run.session.of_type("plugin.verdict") if e.turn == run.session.turn
        ]
        facts = _known_facts(host)
        summary = " ".join(
            part
            for part in (
                f"Khách hỏi: {' '.join(asked)}" if asked else "",
                f"Yêu cầu {unsettled} chưa rõ kết quả, cần đối soát." if unsettled else "",
                support.summary if support else "",
                facts,
            )
            if part
        )
        case = self.desk.open(
            host.session,
            reason=support.reason if support else code,
            summary=truncate_middle(summary or code, 1_500),
            intent=triage.intent if triage else None,
            order_id=triage.order_id if triage else None,
            symptoms=support.symptoms if support else [],
            tried_steps=support.tried_steps if support else [],
            missing_evidence=support.missing_evidence if support else [],
            verified_refs=sorted(host.passages),
            failures=[f for v in verdicts for f in v["failures"]],
            request_id=host.write_unknown,
        )
        host.trace(
            "handoff", channel="audit", reason=code, case_id=case.case_id, status=case.status
        )
        return f"{message} Mã tiếp nhận {case.case_id}, nhân viên sẽ liên hệ lại bạn."


class _Scope(Plugin):
    """Gives helpers built before the turn access to its deadline, signal and log."""

    run: RunState | None = None

    def on_run_start(self, run: RunState) -> None:
        self.run = run


def thread_key(session: Session) -> str:
    # A literal dot separates the two ids, so dots inside either id must be escaped.
    return ".".join(
        quote(log_id(value), safe="").replace(".", "%2E")
        for value in (session.customer_id, session.thread_id)
    )


def describe_receipt(receipt: Receipt) -> str:
    order = f" cho đơn {receipt.order_id}" if receipt.order_id else ""
    if receipt.action == "ticket":
        return f"Đã mở phiếu hỗ trợ{order}. Mã phiếu {receipt.record_id}."
    if receipt.action == "refund":
        amount = f"{receipt.amount_vnd:,}".replace(",", ".")
        return f"Đã hoàn {amount} đ{order}. Mã giao dịch {receipt.record_id}."
    return f"Đã đổi {receipt.sku} cùng mã{order}. Mã giao dịch {receipt.record_id}."


def _known_facts(host: Host) -> str:
    """What was verified before the turn broke off, in plain words."""
    facts = []
    seen = set()
    for result in host.evidence:
        if not result.ok or result.name in seen:
            continue
        seen.add(result.name)
        if result.name == "check_stock":
            count = result.data.available
            state = f"còn {count} sản phẩm" if count else "đã hết hàng"
            facts.append(f"{result.data.sku} hiện {state}.")
        elif result.name == "get_order_status":
            label = {
                "processing": "đang được xử lý",
                "in_transit": "đang vận chuyển",
                "delivered": "đã giao",
                "exchanged": "đã đổi hàng",
                "refunded": "đã hoàn tiền",
            }[result.data.status]
            facts.append(f"Đơn {result.data.order_id} {label}.")
    return f"Phần đã tra được: {' '.join(facts)}" if facts else ""


def safe_message(text: str) -> str:
    if re.search(
        r"\b(mat khau|password|api ?key|khoa api|ma otp|access token)\b", normalise(redact(text))
    ):
        return "[yêu cầu thông tin đăng nhập]"
    return redact(text)


def clean(message: str) -> str:
    """Remove markers reserved for the harness, or a customer could type a system message."""
    while _RESERVED.search(message):  # Repeat: "[har[harness]ness]" survives one pass.
        message = _RESERVED.sub("", message)
    message = message.strip()
    if not message:
        raise ValueError("Tin nhắn trống.")
    return truncate_middle(message, MAX_MESSAGE_CHARS)
