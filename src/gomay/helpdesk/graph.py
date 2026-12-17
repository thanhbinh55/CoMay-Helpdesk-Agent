"""Run conversation in memory. Persist only the approval lifecycle of each proposal."""

import hashlib
import sqlite3
from contextvars import Context
from pathlib import Path
from typing import TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt

from gomay.contracts.agent import Session, Turn
from gomay.contracts.shop import Approval, Proposal
from gomay.harness.abort import AbortSignal
from gomay.harness.loop import pending_approvals

from .agent import HelpdeskAgent, thread_key
from .locking import exclusive
from .shop.business import Refused, check_actor


class State(TypedDict, total=False):
    request_id: str
    fingerprint: str
    approval: dict
    turn: dict


def open_checkpoints(path: Path) -> SqliteSaver:
    path.touch(mode=0o600)
    return SqliteSaver(sqlite3.connect(path, check_same_thread=False))


def fingerprint(proposal: Proposal) -> str:
    return hashlib.sha256(proposal.model_dump_json().encode()).hexdigest()


class HelpdeskGraph:
    """The shop owns proposals. No raw user input is passed into the SQLite graph."""

    def __init__(self, agent: HelpdeskAgent, checkpoints: BaseCheckpointSaver) -> None:
        self.agent = agent
        self.checkpoints = checkpoints
        graph = StateGraph(State, context_schema=Session)
        graph.add_node("approval", self._approval)
        graph.add_node("execute", self._execute)
        graph.add_edge(START, "approval")
        graph.add_edge("approval", "execute")
        graph.add_edge("execute", END)
        self.graph = graph.compile(checkpointer=checkpoints)

    def _lock(self, session: Session):
        key = hashlib.sha256(thread_key(session).encode()).hexdigest()
        return exclusive(
            self.agent.threads.directory / ".graph-locks" / key,
            timeout=self.agent.settings.max_seconds + 10,
        )

    def run_turn(
        self, session: Session, message: str, *, signal: AbortSignal | None = None
    ) -> Turn:
        with self._lock(session):
            try:
                before = self._pending(session)
            except ConnectionError:
                return Turn(
                    status="LIMITED",
                    message="Mình chưa kết nối được với cửa hàng để kiểm tra phiếu đang chờ. Bạn thử lại sau nhé.",
                )
            turn = self.agent.run_turn(session, message, signal=signal)
            try:
                after = self._pending(session)
                for rid in before.keys() - after.keys():
                    if not self.agent.shop.proposal(rid):
                        self.checkpoints.delete_thread(
                            self._config(session, rid)["configurable"]["thread_id"]
                        )
            except ConnectionError:
                # The turn is already logged. Reconcile from the shop on the next connection.
                return turn
            for rid, proposal in after.items():
                config = self._config(session, rid)
                if not self.graph.get_state(config).values:
                    self.graph.invoke(
                        {"request_id": rid, "fingerprint": fingerprint(proposal)},
                        config,
                        durability="sync",
                    )
            return turn

    def _pending(self, session: Session) -> dict[str, Proposal]:
        # A read-only turn must reach dispatch even if the MCP control channel is down.
        # Never consult the local shop as a fallback for a disconnected MCP session.
        if not pending_approvals(self.agent.open_thread(session)):
            return {}
        return {
            p.request_id: p
            for p in self.agent.pending()
            if thread_key(p.session) == thread_key(session)
        }

    def interrupted(self) -> dict[str, tuple[Proposal, Approval]]:
        """Decisions recoverable from the shop or paused between the two graph nodes."""
        found = {}
        for proposal in self.agent.interrupted():
            rid = proposal.request_id
            if decision := self.agent.shop.decision(rid):
                found[rid] = proposal, decision
        # A crash can occur before the shop receives the checkpointed decision.
        for proposal in self.agent.pending():
            rid = proposal.request_id
            snapshot = self.graph.get_state(self._config(proposal.session, rid))
            if snapshot.next == ("execute",) and "approval" in snapshot.values:
                found[rid] = proposal, Approval.model_validate(snapshot.values["approval"])
        return found

    def resume(self, session: Session, approval: Approval) -> Turn:
        # Reject invalid decisions before consuming the interrupt, including on crash recovery.
        with self._lock(session):
            rid = approval.request_id
            proposal = self.agent.shop.proposal(rid)
            if not proposal:
                raise Refused("STALE_APPROVAL")
            if proposal.session != session:
                raise Refused("FORBIDDEN")
            check_actor(session, proposal, approval)
            config = self._config(session, rid)
            snapshot = self.graph.get_state(config)
            state = snapshot.values
            if not state:
                # The shop and append-only session log still suffice if the checkpoint was lost.
                return self.agent.resume(session, approval)
            if state["request_id"] != rid or state["fingerprint"] != fingerprint(proposal):
                raise Refused("STALE_APPROVAL")
            decision = approval.model_dump(mode="json")
            if "approval" in state and state["approval"] != decision:
                raise Refused("STALE_APPROVAL")
            if "turn" in state:
                return Turn.model_validate(state["turn"])
            if snapshot.next == ("execute",) and state.get("approval") == decision:
                command = None
            elif snapshot.interrupts and snapshot.interrupts[0].value == {"request_id": rid}:
                command = Command(resume=decision)
            else:
                raise Refused("STALE_APPROVAL")
            result = self.graph.invoke(command, config, context=session, durability="sync")
            return Turn.model_validate(result["turn"])

    def mermaid(self) -> str:
        flow = self.agent._loop().flow.get_graph()
        flow.extend(self.graph.get_graph(), prefix="staff")
        return flow.draw_mermaid()

    @staticmethod
    def _approval(state: State) -> State:
        return {"approval": interrupt({"request_id": state["request_id"]})}

    def _execute(self, state: State, runtime: Runtime[Session]) -> State:
        approval = Approval.model_validate(state["approval"])
        if state["request_id"] != approval.request_id:
            raise Refused("FORBIDDEN")
        # The resumed model loop runs outside the SQLite graph's execution context.
        # No inherited checkpoint namespace, callbacks or durability settings.
        turn = Context().run(self.agent.resume, runtime.context, approval)
        return {"turn": turn.model_dump(mode="json")}

    @staticmethod
    def _config(session: Session, request_id: str) -> dict:
        key = f"approval:{thread_key(session)}:{request_id}"
        return {"configurable": {"thread_id": key}}
