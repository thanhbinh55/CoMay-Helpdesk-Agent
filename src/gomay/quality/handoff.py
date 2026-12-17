"""Structured handoff packet and human takeover transition (F10, X05, X08)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Literal

from pydantic import AwareDatetime, StrictBool

from gomay.contracts.agent import Session
from gomay.contracts.base import ChunkId, Contract, Text
from gomay.contracts.quality import Event, Failure
from gomay.contracts.shop import SearchResult, ToolResult

from .events import graph_event


class HandoffPacket(Contract):
    run_id: Text
    thread_id: Text
    customer_id: Text
    status: Literal["HUMAN_PENDING", "HUMAN_ACTIVE"]
    reason: Text
    summary: Text
    symptoms: list[Text]
    tried_steps: list[Text]
    verified_refs: list[ChunkId]
    missing_evidence: list[Text]
    failures: list[Failure]
    auto_reply_enabled: StrictBool
    assigned_to: Text | None = None
    assigned_at: AwareDatetime | None = None


def build_handoff_packet(
    session: Session,
    *,
    reason: str,
    summary: str,
    failures: Sequence[Failure] = (),
    evidence: Sequence[ToolResult] = (),
    symptoms: Sequence[str] = (),
    tried_steps: Sequence[str] = (),
    missing_evidence: Sequence[str] = (),
    emit: Callable[[Event], None] | None = None,
) -> HandoffPacket:
    """Create a HUMAN_PENDING handoff packet with auto-reply disabled."""
    verified_refs: list[str] = []
    seen_refs: set[str] = set()
    for result in evidence:
        if isinstance(result, SearchResult):
            for passage in result.data:
                if passage.chunk_id not in seen_refs:
                    seen_refs.add(passage.chunk_id)
                    verified_refs.append(passage.chunk_id)

    packet = HandoffPacket(
        run_id=session.run_id,
        thread_id=session.thread_id,
        customer_id=session.customer_id,
        status="HUMAN_PENDING",
        reason=reason,
        summary=summary,
        symptoms=list(symptoms),
        tried_steps=list(tried_steps),
        verified_refs=verified_refs,
        missing_evidence=list(missing_evidence),
        failures=list(failures),
        auto_reply_enabled=False,
    )
    if emit is not None:
        emit(
            graph_event(
                session,
                event="handoff",
                details={
                    "reason": reason,
                    "status": packet.status,
                    "verified_refs": packet.verified_refs,
                    "missing_evidence": packet.missing_evidence,
                    "auto_reply_enabled": packet.auto_reply_enabled,
                },
            )
        )
    return packet


def accept_handoff(
    packet: HandoffPacket,
    session: Session,
    *,
    staff_id: str,
    at: AwareDatetime,
    emit: Callable[[Event], None] | None = None,
) -> HandoffPacket:
    """Transition a pending handoff packet to HUMAN_ACTIVE when staff claims it."""
    if not staff_id or not staff_id.strip():
        raise ValueError("staff_id must not be empty.")
    if packet.assigned_to is not None or packet.status == "HUMAN_ACTIVE":
        raise ValueError("Handoff packet is already assigned.")

    updated = HandoffPacket.model_validate(
        {
            **packet.model_dump(mode="python"),
            "status": "HUMAN_ACTIVE",
            "auto_reply_enabled": False,
            "assigned_to": staff_id,
            "assigned_at": at,
        }
    )
    if emit is not None:
        emit(
            Event(
                run_id=session.run_id,
                seq=1,
                at=at,
                channel="audit",
                event="handoff_accepted",
                call_id=None,
                request_id=None,
                actor_id=staff_id,
                details={
                    "thread_id": packet.thread_id,
                    "status": updated.status,
                    "auto_reply_enabled": updated.auto_reply_enabled,
                },
            )
        )
    return updated
