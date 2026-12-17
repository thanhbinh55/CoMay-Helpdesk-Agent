import re
import sqlite3
from collections.abc import Callable
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from gomay.contracts.agent import Session, Turn
from gomay.contracts.knowledge import Fact
from gomay.contracts.quality import Draft, Event, Verdict
from gomay.contracts.shop import Approval

from .approval import Approvals
from .context import Conversations, Run, StopTurn, redact
from .planner import InvalidPlan, Model, ModelError, offline_model, plan, requested_action
from .steps import Steps


class State(TypedDict, total=False):
    run: Run
    message: str
    steps: Steps
    index: int
    status: str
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
        graph.add_node("read", self._read)
        graph.add_node("check", self._check)
        graph.add_edge(START, "classify")
        graph.add_edge("classify", "read")
        graph.add_conditional_edges("read", self._next, ["read", "check"])
        graph.add_edge("check", END)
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
        changed_mind = re.search(
            r"\b(thôi|huỷ|hủy|đổi ý|không (đổi|hoàn) nữa|chỉ xem)\b", message, re.I
        )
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
        return {
            "steps": Steps(
                run,
                task,
                redact(message),
                self.read_only,
                self.support,
                tried,
                history=history,
                pending=pending,
            ),
            "index": 0,
        }

    def _read(self, state: State) -> dict:
        steps, index = state["steps"], state["index"]
        try:
            steps.execute(steps.task.steps[index])
        except StopTurn as stop:
            if not steps.replies or stop.turn.status != "LIMITED":
                raise
            steps.replies.append(stop.turn.message)
            return {"index": len(steps.task.steps), "status": "LIMITED"}
        return {"index": index + 1}

    @staticmethod
    def _next(state: State) -> str:
        if state["index"] < len(state["steps"].task.steps):
            return "read"
        return "check"

    def _check(self, state: State) -> dict:
        steps, run = state["steps"], state["run"]
        if steps.action:
            if "status" in state:
                raise StopTurn("LIMITED", "Đã dừng trước thao tác ghi.")
            if self.approvals:
                return {"turn": self.approvals.propose(steps)}
            raise StopTurn("HUMAN_PENDING", "Cần nhân viên xử lý yêu cầu ghi.")
        if not steps.replies:
            raise StopTurn("NEED_INPUT", "Bạn cho biết thêm yêu cầu cần xử lý nhé.")
        draft = steps.draft()
        status = "LIMITED" if self.read_only else state.get("status", steps.status)
        verdict = self.verify(run.session, draft, run.evidence, self.events)
        if verdict.decision == "revise":
            # A revision can change wording only. Never return to tool execution.
            try:
                data = run.model_call(
                    "draft",
                    {
                        "draft": draft.model_dump(),
                        "schema": Draft.model_json_schema(),
                        "failures": [f.model_dump() for f in verdict.failures],
                        "evidence": [r.model_dump(mode="json") for r in run.evidence],
                    },
                )
                draft = Draft.model_validate(data).model_copy(update={"call_ids": draft.call_ids})
                verdict = self.verify(run.session, draft, run.evidence, self.events)
            except (ValueError, ModelError):
                pass
        if verdict.decision != "pass":
            raise StopTurn("HUMAN_PENDING", "Cần nhân viên xác minh.")
        return {"turn": Turn(status=status, message=draft.message)}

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
            self.history.append(session, message, turn)
        return turn

    def resume(self, session: Session, approval: Approval) -> Turn:
        if not self.approvals:
            raise ValueError("Phiên chỉ đọc.")
        return self.approvals.resume(session, approval)
