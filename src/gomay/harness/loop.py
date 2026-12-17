"""The agent loop, after Pi `packages/agent/src/agent-loop.ts` and `agent.ts`.

    build context -> model proposes -> harness runs tools -> log results -> check stop rules

Only the second stage belongs to the model. Business lives in tools, stop rules live in plugins.

A write never runs inside the model's turn unless someone answers right away. When the approver defers,
the request is logged and the turn ends as WAITING. `resume` continues the same thread later, in any
process, from nothing but the log.
"""

import json
import logging
import re
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, replace
from functools import cached_property
from typing import Any, TypedDict, TypeVar

from langgraph.graph import END, START, StateGraph

from gomay.models.base import ModelClient, ModelError, ModelEvent

from .abort import Aborted, AbortSignal
from .permission import (
    DENIAL_HINTS,
    Access,
    ApprovalRequest,
    Approver,
    Outcome,
    Permissions,
    decide,
)
from .plugin import Amend, CallRecord, Plugin, Retry, RunState, Stop, StopReason
from .privacy import redact
from .session import LogEvent, Session, SessionError
from .text import truncate_middle
from .tools import PreparedCall, Tool, ToolError, ToolRegistry, ToolResult, failure
from .types import ModelReply, ToolCall, Usage

log = logging.getLogger(__name__)
T = TypeVar("T")

# Special tokens or broken bytes inside text are a decoding fault, never real content.
GARBLED = re.compile(r"<\|[^|<>]{1,40}\|>|<unk>|</?s>|\ufffd")

# Turns a stop without an answer into words for the customer (run_error_handlers in the Agents SDK).
Finalizer = Callable[[RunState, Stop], str]


def default_finalizer(run: RunState, stop: Stop) -> str:
    return stop.answer or f"Chưa có câu trả lời: {stop.detail or stop.code}."


@dataclass(frozen=True)
class RunResult:
    answer: str
    stop: Stop
    steps: int
    usage: Usage
    elapsed: float
    calls: list[CallRecord]
    request_id: str | None = None


@dataclass(frozen=True)
class Pending:
    """An approval still open in a log."""

    request: ApprovalRequest
    call: ToolCall
    turn: int


def pending_approvals(session: Session) -> list[Pending]:
    decided = {e.data["request_id"] for e in session.of_type("approval.decided")}
    return [
        _pending(e)
        for e in session.of_type("approval.asked")
        if e.data["request"]["request_id"] not in decided
    ]


def _pending(event: LogEvent) -> Pending:
    data = event.data
    return Pending(ApprovalRequest(**data["request"]), ToolCall(**data["call"]), event.turn)


class FlowState(TypedDict, total=False):
    run: RunState
    reply: ModelReply
    stop: Stop | None
    feedback: str


class AgentLoop:
    def __init__(
        self,
        model: ModelClient,
        tools: ToolRegistry,
        system: str,
        *,
        plugins: Sequence[Plugin] = (),
        permissions: Permissions = Permissions(),
        approver: Approver | None = None,
        finalizer: Finalizer = default_finalizer,
    ) -> None:
        self.model = model
        self.tools = tools
        self.system = system
        self.plugins = plugins
        self.permissions = permissions
        self.approver = approver
        self.finalizer = finalizer
        self._inbox: list[str] = []
        self._lock = threading.Lock()
        self._accepting = False

    # --- callable from other threads ---

    def steer(self, text: str) -> bool:
        """False means the host must start a new turn for this message."""
        with self._lock:
            if not self._accepting:
                return False
            self._inbox.append(text)
            return True

    def take_unread(self) -> list[str]:
        with self._lock:
            unread, self._inbox = self._inbox, []
            return unread

    def _seal_if_empty(self) -> bool:
        # Atomically decide which side of the last answer the next message belongs to.
        with self._lock:
            if self._inbox:
                return False
            self._accepting = False
            return True

    # --- entry points ---

    def new_run(
        self, session: Session, signal: AbortSignal | None = None, host: Any = None
    ) -> RunState:
        schemas = [
            tool.schema()
            for tool in self.tools
            if self.permissions.check(tool.name, tool.side_effect) is not Access.DENY
        ]
        return RunState(session, self.model, self.system, schemas, signal or AbortSignal(), host)

    def run(
        self, session: Session, text: str, *, signal: AbortSignal | None = None, host: Any = None
    ) -> RunResult:
        """One full turn. Always returns, unless the log itself cannot be written."""
        with self._lock:
            self._accepting = True
        session.start_turn(text)
        return self._guarded(self.new_run(session, signal, host), lambda run: self._open(run, text))

    def resume(
        self,
        session: Session,
        request_id: str,
        outcome: Outcome,
        *,
        actor: str,
        signal: AbortSignal | None = None,
        host: Any = None,
        recover: bool = False,
    ) -> RunResult:
        """Continue a thread that waits for a decision. Each request can be answered once."""
        waiting = {p.request.request_id: p for p in pending_approvals(session)}
        # Only hosts able to reconcile a durable transaction may resume a decided call.
        if recover:
            expected = {"request_id": request_id, "outcome": outcome.value, "actor": actor}
            if not any(e.data == expected for e in session.of_type("approval.decided")):
                raise SessionError("Quyết định không khớp với nhật ký.")
            waiting = {
                p.request.request_id: p for p in map(_pending, session.of_type("approval.asked"))
            }
        if request_id not in waiting:
            raise SessionError(f"Không có yêu cầu {request_id} đang chờ trong hội thoại này.")
        if outcome is Outcome.DEFERRED:
            raise ValueError("A resume needs a final decision.")
        session.start_turn(request_id, kind="resume")
        run = self.new_run(session, signal, host)
        return self._guarded(
            run, lambda r: self._continue(r, waiting[request_id], outcome, actor, recover)
        )

    @classmethod
    def cancel(cls, session: Session, request_id: str, *, actor: str) -> bool:
        """Withdraw an open request, for example when the customer changes their mind."""
        if request_id not in {p.request.request_id for p in pending_approvals(session)}:
            return False
        cls._decided(session, request_id, Outcome.CANCELLED, actor)
        return True

    def _guarded(self, run: RunState, body: Callable[[RunState], Stop]) -> RunResult:
        try:
            for plugin in self.plugins:
                plugin.on_run_start(run)
            stop = body(run)
        except (Aborted, KeyboardInterrupt):
            stop = Stop(StopReason.INTERRUPTED, "user_abort")
        except ModelError as error:
            late = run.deadline is not None and time.monotonic() >= run.deadline
            if error.kind == "timeout" and late:
                stop = Stop(StopReason.BUDGET, "seconds", f"hết giờ sau {run.elapsed:.0f} giây")
            else:
                stop = Stop(StopReason.STUCK, f"model_{error.kind}", str(error))
        except SessionError:
            raise
        except Exception as error:
            log.exception("The harness failed")
            stop = Stop(StopReason.STUCK, "harness_error", type(error).__name__)
        with self._lock:
            self._accepting = False
        return self._finish(run, stop)

    def _open(self, run: RunState, text: str) -> Stop:
        return self._receive(run, text) or self._loop(run)

    def _continue(
        self, run: RunState, pending: Pending, outcome: Outcome, actor: str, recover: bool
    ) -> Stop:
        request = pending.request
        if not recover:
            self._decided(run.session, request.request_id, outcome, actor)
        verdict = (
            "đã được duyệt, kết quả ở ngay dưới" if outcome is Outcome.ALLOWED else "bị từ chối"
        )
        run.session.append("harness.message", content=f"Yêu cầu {request.request_id} {verdict}.")
        if outcome is not Outcome.ALLOWED:
            return Stop(StopReason.DENIED, f"approval_{outcome.value}", request.request_id)
        prepared = self.tools.prepare(pending.call)
        if not isinstance(prepared, PreparedCall):
            return Stop(StopReason.STUCK, "approved_call_invalid", request.request_id)
        prepared = replace(prepared, request_id=request.request_id)
        if prepared.args.model_dump(mode="json") != request.arguments:
            return Stop(StopReason.STUCK, "approved_call_changed", request.request_id)
        run.step = run.session.step = 1
        # A fresh call id: the old one already has its "waiting" result in history.
        call = replace(
            pending.call, id=f"{pending.call.id}:{request.request_id}:{run.session.turn}"
        )
        run.session.append("step.started")
        run.session.append(
            "assistant.message",
            content="",
            tool_calls=[asdict(call)],
            finish_reason="harness",
        )
        run.session.append(
            "tool.started", call_id=call.id, name=call.name, arguments=call.arguments
        )
        self._execute(run, [(call, _signature(call, prepared), replace(prepared, call=call))])
        return self._loop(run)

    @staticmethod
    def _decided(session: Session, request_id: str, outcome: Outcome, actor: str) -> None:
        session.append(
            "approval.decided", request_id=request_id, outcome=outcome.value, actor=actor
        )

    # --- the loop ---

    @cached_property
    def flow(self):
        """Short-lived nodes share the existing plugin state. Never checkpoint model I/O."""
        graph = StateGraph(FlowState)
        graph.add_node("converse", self._converse)
        graph.add_node("decide", self._decide)
        graph.add_node("tools", self._tools)
        graph.add_node("check", self._check)
        graph.add_node("revise", self._revise)
        graph.add_edge(START, "converse")
        for node, target in (("converse", "decide"), ("tools", "converse"), ("check", "revise")):
            graph.add_conditional_edges(
                node, lambda s: bool(s.get("stop")), {True: END, False: target}
            )
        graph.add_conditional_edges(
            "decide", lambda s: bool(s["reply"].tool_calls), {True: "tools", False: "check"}
        )
        graph.add_edge("revise", "converse")
        return graph.compile(checkpointer=False)

    def _loop(self, run: RunState) -> Stop:
        # Budgets and loop guards decide when to stop, including long generic harness runs.
        return self.flow.invoke({"run": run}, {"recursion_limit": 1000})["stop"]

    def _converse(self, state: FlowState) -> FlowState:
        run = state["run"]
        run.signal.check()
        for extra in self.take_unread():
            if stop := self._receive(run, extra):
                return {"stop": stop}
        return {"stop": _first(plugin.check_stop(run) for plugin in self.plugins)}

    def _decide(self, state: FlowState) -> FlowState:
        run = state["run"]
        run.step += 1
        run.session.step = run.step
        run.session.append("step.started")
        if run.required_reads and run.allow_tools:
            # A plugin may need fresh evidence before the model sees a follow-up.
            # Use the same permissions, budget, audit and tool result path as model calls.
            if any(not (tool := self.tools.get(c.name)) or tool.writes for c in run.required_reads):
                raise ValueError("Only read tools may be scheduled by plugins")
            reply = ModelReply(tool_calls=tuple(run.required_reads), finish_reason="harness")
            run.required_reads.clear()
            run.session.append(
                "assistant.message",
                content="",
                tool_calls=[asdict(c) for c in reply.tool_calls],
                finish_reason="harness",
            )
        else:
            reply = self._ask_model(run)
        run.signal.check()
        return {"reply": reply}

    def _tools(self, state: FlowState) -> FlowState:
        return {"stop": self._run_tools(state["run"], state["reply"])}

    def _check(self, state: FlowState) -> FlowState:
        verdict = self._judge(state["run"], state["reply"])
        if isinstance(verdict, Stop):
            if verdict.answer is None or self._seal_if_empty():
                return {"stop": verdict}
            verdict = Retry(
                "Câu trả lời vừa rồi CHƯA được gửi vì khách mới nhắn thêm. Đọc tin nhắn mới bên dưới rồi "
                "viết một câu trả lời đầy đủ cho tất cả."
            )
        return {"feedback": verdict.feedback}

    def _revise(self, state: FlowState) -> FlowState:
        state["run"].session.append("harness.message", content=state["feedback"])
        return {}

    def _receive(self, run: RunState, text: str) -> Stop | None:
        run.questions.append(text)
        stop = None
        try:
            for plugin in self.plugins:
                stop = stop or plugin.on_message(run, text)
        finally:
            run.session.append("user.message", content=text, context=dict(run.context))
        return stop

    def _ask_model(self, run: RunState) -> ModelReply:
        while True:
            for plugin in self.plugins:
                plugin.before_model(run)
            started = time.monotonic()
            try:
                reply = self.model.complete(
                    run.system,
                    run.session.messages,
                    tools=run.tool_schemas,
                    allow_tools=run.allow_tools,
                    deadline=run.deadline,
                    signal=run.signal,
                    listener=lambda event: _relay(run.session, event),
                )
                break
            except ModelError as error:
                if not any([plugin.on_model_error(run, error) for plugin in self.plugins]):
                    raise
        # The host names calls. Vendor ids may repeat between replies and would blur the audit trail.
        first = 1 + len(run.session.of_type("tool.started"))
        calls = tuple(replace(c, id=f"t{first + i}") for i, c in enumerate(reply.tool_calls))
        reply = replace(reply, text=redact(reply.text), tool_calls=calls)
        run.session.append(
            "assistant.message",
            content=reply.text,
            tool_calls=[asdict(call) for call in reply.tool_calls],
            finish_reason=reply.finish_reason,
            usage=asdict(reply.usage),
            model=reply.model,
            duration_ms=round((time.monotonic() - started) * 1000),
        )
        return reply

    # --- tools ---

    def _run_tools(self, run: RunState, reply: ModelReply) -> Stop | None:
        """Check calls one by one, run the batch, log results in the order the model asked."""
        parked: list[ApprovalRequest] = []
        planned = [(call, *self._plan(run, reply, call, parked)) for call in reply.tool_calls]
        self._execute(run, planned)
        if parked and self._seal_if_empty():
            return Stop(StopReason.WAITING, "approval", parked[0].request_id)
        return None

    def _execute(
        self, run: RunState, planned: list[tuple[ToolCall, str, PreparedCall | ToolResult]]
    ) -> None:
        ready = [outcome for _, _, outcome in planned if isinstance(outcome, PreparedCall)]
        results = iter(self.tools.dispatch(ready, run.signal, run.host))
        for call, signature, outcome in planned:
            ran = isinstance(outcome, PreparedCall)
            result = next(results) if ran else outcome
            tool = self.tools.get(call.name)
            name = tool.name if tool else call.name
            record = CallRecord(
                run.step, call.id, name, signature, result, ran and outcome.tool.writes
            )
            run.calls.append(record)
            amends = [a for plugin in self.plugins if (a := plugin.after_tool(run, record))]
            run.session.append(
                "tool.result",
                call_id=call.id,
                name=name,
                signature=signature,
                content=_present(result, tool, amends),  # What the model reads, maybe shortened.
                payload=result.payload,  # The full result, for verification and replay.
                duration_ms=result.duration_ms,
            )

    def _plan(
        self, run: RunState, reply: ModelReply, call: ToolCall, parked: list[ApprovalRequest]
    ) -> tuple[str, PreparedCall | ToolResult]:
        """May this call run? In order: well formed, permitted, accepted by plugins, approved."""
        run.session.append(
            "tool.started", call_id=call.id, name=call.name, arguments=call.arguments
        )
        if reply.finish_reason == "length":
            # Truncated JSON can still parse with arguments missing, so nothing of it runs.
            outcome = failure(
                "truncated_call", "Câu trả lời chạm trần độ dài. Gọi lại ngắn gọn hơn."
            )
        elif redact(call.arguments) != call.arguments:
            outcome = failure("private_data", "Không đưa thông tin riêng tư vào lời gọi.")
        elif not run.allow_tools:
            outcome = failure(
                "tools_disabled", "Không được gọi công cụ nữa. Trả lời bằng dữ liệu đã có."
            )
        else:
            outcome = self.tools.prepare(call)
        if not isinstance(outcome, PreparedCall):
            return _signature(call, None), outcome
        signature, tool = _signature(call, outcome), outcome.tool
        if tool.writes and self._inbox:
            return signature, failure(
                "new_message", "Khách vừa nhắn thêm. Đọc lại trước khi lập yêu cầu."
            )
        access = self.permissions.check(tool.name, tool.side_effect)
        if access is Access.DENY:
            return signature, failure("forbidden", "Công cụ này không được dùng ở đây.")
        blocked = _first(plugin.before_tool(run, tool, signature) for plugin in self.plugins)
        if blocked or access is Access.ALLOW and not tool.writes:
            return signature, blocked or outcome
        return signature, self._ask_approval(run, outcome, access, parked)

    def _ask_approval(
        self,
        run: RunState,
        prepared: PreparedCall,
        access: Access,
        parked: list[ApprovalRequest],
    ) -> PreparedCall | ToolResult:
        tool = prepared.tool
        if parked:
            return failure(
                "approval_pending", "Mỗi lần chỉ trình duyệt một yêu cầu. Chờ kết quả đã."
            )
        details: dict[str, Any] = {}
        request_id, summary = prepared.call.id, ""
        if tool.plan:
            try:
                plan = tool.plan(prepared.args, self.tools.context(prepared, run.signal, run.host))
            except ToolError as error:
                return failure(error.error, error.hint)
            except Exception:
                log.exception("%s could not be planned", tool.name)
                return failure(
                    "unavailable", "Chưa lập được đề xuất. Báo khách là hiện chưa thực hiện được."
                )
            request_id, summary, details = plan.request_id, plan.summary, plan.details
        prepared = replace(prepared, request_id=request_id)
        request = ApprovalRequest(
            request_id=request_id,
            tool=tool.name,
            side_effect=int(tool.side_effect),
            arguments=prepared.args.model_dump(mode="json"),
            summary=summary,
            details=details,
        )
        run.session.append("approval.asked", request=asdict(request), call=asdict(prepared.call))
        if access is Access.ALLOW:
            self._decided(run.session, request_id, Outcome.ALLOWED, "policy")
            return prepared
        outcome = decide(self.approver, request)
        if outcome is Outcome.DEFERRED:
            parked.append(request)
            return ToolResult({"ok": True, "status": "waiting_approval", "request_id": request_id})
        self._decided(run.session, request_id, outcome, "approver")
        if outcome is Outcome.ALLOWED:
            return prepared
        return failure(f"approval_{outcome.value}", DENIAL_HINTS[outcome])

    # --- answers ---

    def _judge(self, run: RunState, reply: ModelReply) -> Stop | Retry:
        if reply.finish_reason == "length":
            return Retry("Câu trả lời bị cắt vì quá dài. Viết lại ngắn gọn hơn.")
        if reply.finish_reason == "tool_calls":
            return Retry(
                "Bạn báo sẽ gọi công cụ nhưng không kèm lời gọi nào. Gọi lại, hoặc trả lời khách."
            )
        if GARBLED.search(reply.text):
            return Retry("Câu trả lời vừa rồi bị lỗi ký tự. Viết lại toàn bộ câu trả lời.")
        if not reply.text:
            return Retry("Bạn chưa trả lời gì. Gọi công cụ hoặc trả lời khách theo kết quả ở trên.")
        # A closing budget call still has to pass every answer check.
        verdicts = [v for plugin in self.plugins if (v := plugin.on_final(run, reply.text))]
        for verdict in verdicts:
            if isinstance(verdict, Stop) and verdict.answer is None:
                return verdict
        retry = _first(v for v in verdicts if isinstance(v, Retry))
        if retry:
            return retry
        return (
            verdicts[0] if verdicts else Stop(StopReason.COMPLETED, "answered", answer=reply.text)
        )

    def _finish(self, run: RunState, stop: Stop) -> RunResult:
        run.session.close_open_calls()
        try:
            answer = self.finalizer(run, stop)
        except Exception:
            log.exception("No closing message")
            answer = default_finalizer(run, stop)
        if stop.answer != answer:
            # The harness spoke for the model. Log its words, so the next turn reads what was said.
            run.session.append(
                "assistant.message", content=answer, tool_calls=[], finish_reason="harness"
            )
        request_id = stop.detail if stop.reason in (StopReason.WAITING, StopReason.DENIED) else None
        usage = run.usage
        run.session.append(
            "turn.completed",
            reason=stop.reason.value,
            code=stop.code,
            detail=stop.detail,
            answer=answer,
            steps=run.step,
            tool_calls=len(run.calls),
            spent=asdict(usage),  # Not named `usage`, which would be added to the total again.
            elapsed_ms=round(run.elapsed * 1000),
        )
        for plugin in self.plugins:
            plugin.on_finish(run, stop, answer)
        return RunResult(answer, stop, run.step, usage, run.elapsed, run.calls, request_id)


def _relay(session: Session, event: ModelEvent) -> None:
    """Streaming text is only for watching. Retries and fallbacks explain delays, so they are logged."""
    if event.kind == "text":
        session.emit("assistant.delta", **event.data)
    else:
        session.append(f"model.{event.kind}", **event.data)


def _present(result: ToolResult, tool: Tool | None, amends: list[Amend]) -> str:
    limit = tool.max_result_chars if tool else Tool.max_result_chars
    replaced = _first(amend.content for amend in amends)
    content = truncate_middle(replaced, limit) if replaced else result.render(limit)
    return "\n".join([content, *(f"[harness] {a.note}" for a in amends if a.note)])


def _first(values: Iterable[T | None]) -> T | None:
    return next((value for value in values if value is not None), None)


def _signature(call: ToolCall, prepared: PreparedCall | None) -> str:
    """Taken after validation, so "kb 68" and "KB68" count as the same call."""
    if prepared is None:
        return call.arguments
    arguments = prepared.args.model_dump(mode="json", exclude_defaults=True)
    return json.dumps(arguments, ensure_ascii=False, sort_keys=True)
