"""Trusted state of one turn. Tools and plugins share it, the model never sees it."""

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from gomay.contracts.agent import Session, Triage
from gomay.contracts.knowledge import Passage
from gomay.contracts.quality import Event
from gomay.contracts.shop import (
    Approval,
    Proposal,
    Receipt,
    SearchResult,
    ToolCall,
    ToolError,
    ToolResult,
    WriteCall,
)
from gomay.knowledge.support import SupportDecision


class Shop(Protocol):
    """Contract v1 of module C. `ShopService`, `McpShop` and the team's own gateway all fit."""

    def dispatch(
        self,
        session: Session,
        call: ToolCall,
        proposal: Proposal | None = None,
        approval: Approval | None = None,
    ) -> ToolResult: ...

    def propose(
        self, session: Session, call: WriteCall, evidence: list[ToolResult]
    ) -> Proposal | ToolError: ...

    def record_decision(self, session: Session, approval: Approval) -> None: ...

    def proposal(self, request_id: str) -> Proposal | None: ...

    def decision(self, request_id: str) -> Approval | None: ...

    def pending(self) -> list[Proposal]: ...

    def cancel(self, request_id: str) -> None: ...


@dataclass
class Host:
    session: Session
    shop: Shop
    emit: Callable[[Event], None]
    triage: Triage | None = None
    phone: str | None = None  # Read by code, never logged and never sent to a model.
    refund_inquiry: tuple[str, str] | None = None
    recovering: bool = False
    evidence: list[ToolResult] = field(default_factory=list)
    receipts: list[Receipt] = field(default_factory=list)  # Verified in this turn.
    settled: list[Receipt] = field(
        default_factory=list
    )  # Verified earlier on this thread. Receipts never change.
    pending_ids: set[str] = field(default_factory=set)
    filtered_refs: frozenset[str] = frozenset()
    memory_dates: set[dt.date] = field(default_factory=set)
    write_unknown: str | None = None  # A request of this turn whose outcome nobody could confirm.
    frozen: str | None = None  # The same, left open by an earlier turn. Staff must settle it first.
    support: SupportDecision | None = None
    support_message: str = ""
    noted: bool = False
    tried: list[str] = field(default_factory=list)
    passages: dict[str, Passage] = field(
        default_factory=dict
    )  # Everything this thread has retrieved.

    def call(
        self,
        call: ToolCall,
        proposal: Proposal | None = None,
        approval: Approval | None = None,
    ) -> ToolResult:
        """The only way to the shop. Results become evidence for the answer check."""
        result = self.shop.dispatch(self.session, call, proposal, approval)
        self.evidence.append(result)
        if isinstance(result, SearchResult):
            self.passages.update({p.chunk_id: p for p in result.data})
            removed = sorted(self.filtered_refs.intersection(p.chunk_id for p in result.data))
            if removed:
                self.trace(
                    "injection_filtered",
                    channel="audit",
                    call_id=call.call_id,
                    source="search_policy",
                    chunk_ids=removed,
                    note_redacted=True,
                )
        return result

    def trace(
        self,
        event: str,
        /,
        *,
        channel: str = "trace",
        call_id: str | None = None,
        request_id: str | None = None,
        actor: str = "harness",
        **details,
    ) -> None:
        self.emit(
            Event(
                run_id=self.session.run_id,
                seq=1,
                at=self.session.as_of,
                channel=channel,
                event=event,
                call_id=call_id,
                request_id=request_id,
                actor_id=actor,
                details=details,
            )
        )

    @property
    def today(self) -> dt.date:
        return self.session.as_of.date()
