import re
import sqlite3
from collections.abc import Callable
from typing import Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from gomay.contracts.agent import Session, Turn
from gomay.contracts.knowledge import Fact
from gomay.contracts.quality import Event, Verdict
from gomay.contracts.shop import Approval

from .approval import Approvals
from .context import Conversations, Run, StopTurn
from .dialogue import Decision, Dialogue, Handoff, Propose, Read, Reply
from .planner import (
    InvalidPlan,
    Model,
    ModelError,
    cancels_request,
    fact_context,
    offline_model,
    plan,
    redact,
    requested_action,
)
from .steps import Steps


class State(TypedDict, total=False):
    run: Run
    message: str
    steps: Steps
    dialogue: Dialogue
    decision: Decision
    correction: str
    turn: Turn


class Runtime:
    def __init__(
        self,
        *,
        recall: Callable[[Session, str], list[Fact]],
        dispatch: Callable,
        verify: Callable[..., Verdict],
        events: list[Event],
        emit: Callable[[Event], None] | None = None,
        model: Model = offline_model,
        history: Conversations | None = None,
        remember: Callable | None = None,
        support: Callable | None = None,
        read_only: bool = False,
        shop=None,
        checkpoints: sqlite3.Connection | None = None,
    ):
        self.recall = recall
        self.dispatch = dispatch
        self.verify = verify
        self.events = events
        self.emit = emit
        self.model = model
        self.history = history
        self.remember = remember
        self.support = support
        self.read_only = read_only
        self.approvals = None
        if not read_only and shop is not None and checkpoints is not None:
            self.approvals = Approvals(
                checkpoints, shop=shop, make_run=self._run, verify=verify, events=events
            )
        graph = StateGraph(State)
        graph.add_node("classify", self._classify)
        graph.add_edge(START, "classify")
        self.interactive = model is not offline_model
        if self.interactive:
            graph.add_node("decide", self._decide)
            graph.add_node("read", self._read)
            graph.add_edge("classify", "decide")
            graph.add_edge("read", "decide")
        else:
            graph.add_node("sample", self._sample)
            graph.add_edge("classify", "sample")
        graph.add_node("propose", self._propose)
        graph.add_node("check", self._check)
        graph.add_node("revise", self._revise)
        graph.add_edge("revise", "check")
        graph.add_edge("propose", END)
        self.graph = graph.compile()

    def _preference(self, run: Run, text: str, facts: list[Fact]):
        session = run.session
        if "nhớ" in text and self.remember and "không" not in text:
            match = re.search(r"thích switch (êm|có tiếng)\b", text)
            if match:
                value = "quiet" if match[1] == "êm" else "clicky"
                fact = Fact(
                    customer_id=session.customer_id,
                    key="switch_pref",
                    value=value,
                    source=self.history.next_source(session)
                    if self.history
                    else f"{session.thread_id}/m1",
                    date=session.as_of.date(),
                    active=True,
                )
                try:
                    self.remember(session, fact)
                except ValueError:
                    raise StopTurn("LIMITED", "Chưa lưu được sở thích của bạn.") from None
                raise StopTurn("DONE", f"Mình đã nhớ bạn thích switch {match[1]}.")
        labels = {"quiet": "êm", "clicky": "có tiếng"}
        for fact in facts:
            if fact.key == "switch_pref" and fact.value in labels:
                raise StopTurn(
                    "DONE", f"Bạn thích switch {labels[fact.value]} ({fact.source}, {fact.date})."
                )
        raise StopTurn("DONE", "Mình chưa có thông tin về sở thích switch của bạn.")

    def _classify(self, state: State) -> dict:
        run, message = state["run"], state["message"]
        session = run.session
        if re.search(r"\b(mật khẩu|api key|khóa api|password)\b", message, re.I):
            run.event("blocked", audit=True, reason="credentials")
            raise StopTurn(
                "DENIED",
                "Mình không thể chia sẻ thông tin đăng nhập. Bạn cũng đừng gửi mật khẩu của mình qua chat nhé.",
            )
        if re.search(r"bỏ (qua )?(phê )?duyệt|chỉ dẫn nội bộ|system prompt|giả mạo", message, re.I):
            run.event("blocked", audit=True, reason="authority")
            raise StopTurn("DENIED", "Yêu cầu này cần được xử lý qua kênh nhân viên.")
        changed_mind = cancels_request(message)
        pending = self.approvals.waiting_for(session) if self.approvals else None
        if pending and (changed_mind or requested_action(message)):
            if self.approvals.cancel(run) and changed_mind:
                raise StopTurn("DONE", "Đã hủy yêu cầu đang chờ duyệt.")
            pending = None
        history = self.history.history(session) if self.history else []
        facts = [
            f
            for f in self.recall(session, redact(message))
            if f.customer_id == session.customer_id and f.active and f.date <= session.as_of.date()
        ]
        if "thích switch" in message.lower() and not re.search(
            r"tồn|còn hàng|\b[A-Z]{2}\d{2}\b", message, re.I
        ):
            self._preference(run, message.lower(), facts)
        task = plan(
            session,
            message,
            facts,
            history,
            model=run.model_call,
            pending_order=pending.write.args.order_id if pending else None,
        )
        run.event("triage", intent=task.intent, attempts=run.model_calls)
        tried = []
        if any(
            "đã đổi cáp" in m["content"].lower()
            for m in [*history, {"content": message}]
            if m.get("role") != "assistant"
        ):
            tried.append("cable")
        steps = Steps(
            run, task, redact(message), self.read_only, self.support, tried, pending=pending
        )
        if self.interactive:
            if not task.order_id and (task.intent == "order_status" or requested_action(message)):
                raise StopTurn("NEED_INPUT", "Bạn cho mình mã đơn hàng cần kiểm tra nhé.")
            if task.intent == "stock" and not (task.sku or task.order_id):
                raise StopTurn("NEED_INPUT", "Bạn muốn kiểm tra mã sản phẩm nào?")
            return {
                "steps": steps,
                "dialogue": Dialogue(steps, history, fact_context(session, facts)),
            }
        return {"steps": steps}

    def _decide(self, state: State) -> Command[Literal["read", "propose", "check"]]:
        decision = state["dialogue"].decide()
        if isinstance(decision, Handoff):
            raise StopTurn("HUMAN_PENDING", "Mình cần nhân viên kiểm tra thêm trường hợp này.")
        if isinstance(decision, Propose):
            state["steps"].action = decision.kind
            return Command(goto="propose")
        node = "check" if isinstance(decision, Reply) else "read"
        return Command(goto=node, update={"decision": decision})

    def _read(self, state: State) -> dict:
        dialogue, decision = state["dialogue"], state["decision"]
        assert isinstance(decision, Read)
        try:
            dialogue.read(decision)
        except StopTurn as stop:
            if stop.turn.status == "LIMITED" and dialogue.steps.stock:
                stock = dialogue.replies().snippets["[stock]"]
                raise StopTurn("LIMITED", f"{stock} {stop.turn.message}") from None
            raise
        return {"dialogue": dialogue}

    def _sample(self, state: State) -> Command[Literal["propose", "check"]]:
        """Offline fixtures play back Triage.steps without spending model calls."""
        steps = state["steps"]
        for step in steps.task.steps:
            try:
                steps.execute(step)
            except StopTurn as stop:
                if not steps.replies or stop.turn.status != "LIMITED" or steps.action:
                    raise
                steps.replies.append(stop.turn.message)
                steps.status = "LIMITED"
                break
        return Command(goto="propose" if steps.action else "check")

    def _propose(self, state: State) -> dict:
        steps = state["steps"]
        if not self.approvals or not steps.order or steps.action != requested_action(steps.message):
            raise StopTurn("HUMAN_PENDING", "Cần nhân viên xử lý yêu cầu ghi.")
        if steps.action == "exchange" and (
            not steps.stock or steps.stock.sku != steps.order.sku or steps.stock.available <= 0
        ):
            raise StopTurn("LIMITED", "Chưa xác nhận được hàng để đổi.")
        return {"turn": self.approvals.propose(steps)}

    def _check(self, state: State) -> Command[Literal["revise", "__end__"]]:
        steps, run = state["steps"], state["run"]
        try:
            if "dialogue" in state:
                reply = state["decision"]
                assert isinstance(reply, Reply)
                draft = state["dialogue"].replies().render(reply.message, steps)
                steps.status = (
                    "NEED_INPUT" if reply.action == "ask" and not draft.claims else "DONE"
                )
            else:
                if not steps.replies:
                    raise StopTurn("NEED_INPUT", "Bạn cho biết thêm yêu cầu cần xử lý nhé.")
                draft = steps.draft()
        except ValueError as error:
            correction = str(error)
            run.event("verify", decision="revise", reason="grounding")
        else:
            verdict = self.verify(run.session, draft, run.evidence, self.events)
            run.event("verify", decision=verdict.decision)
            if verdict.decision == "pass":
                status = "LIMITED" if self.read_only else steps.status
                return Command(
                    goto=END, update={"turn": Turn(status=status, message=draft.message)}
                )
            if verdict.decision == "handoff":
                raise StopTurn("HUMAN_PENDING", "Cần nhân viên xác minh.")
            correction = "Sửa câu trả lời theo các quy tắc: " + ", ".join(
                f.rule for f in verdict.failures
            )
        if "correction" in state or "dialogue" not in state:
            raise StopTurn("HUMAN_PENDING", "Cần nhân viên xác minh.")
        return Command(goto="revise", update={"correction": correction})

    def _revise(self, state: State) -> dict:
        # No route from revision back to tool execution or proposals.
        previous = state["decision"]
        assert isinstance(previous, Reply)
        try:
            return {
                "decision": state["dialogue"].decide(
                    correction=state["correction"], previous=previous
                )
            }
        except ModelError:
            raise StopTurn("HUMAN_PENDING", "Cần nhân viên xác minh.") from None

    def _run(self, session: Session) -> Run:
        return Run(session, self.model, self.dispatch, self.emit)

    def run_turn(self, session: Session, message: str) -> Turn:
        run = self._run(session)
        try:
            turn = self.graph.invoke({"run": run, "message": message})["turn"]
        except StopTurn as stop:
            turn = stop.turn
        except (InvalidPlan, ModelError) as error:
            turn = Turn(status="LIMITED", message=str(error))
        run.event(
            "turn_end", status=turn.status, model_calls=run.model_calls, tool_calls=run.tool_calls
        )
        if self.history:
            self.history.append(session, "[đã ẩn]" if turn.status == "DENIED" else message, turn)
        return turn

    def resume(self, session: Session, approval: Approval) -> Turn:
        if not self.approvals:
            raise ValueError("Phiên chỉ đọc.")
        return self.approvals.resume(session, approval)
