"""Trace and audit event logging, JSONL persistence, and Event v1 builders."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from gomay.contracts.agent import Session
from gomay.contracts.quality import Event

from .sanitize import sanitize_details

TRACE_FILENAME = "trace.jsonl"
AUDIT_FILENAME = "audit.jsonl"


def _validate_run_dir_name(run_id: str | None) -> str:
    if (
        not run_id
        or not run_id.strip()
        or run_id in {".", ".."}
        or "/" in run_id
        or "\\" in run_id
        or ".." in run_id
    ):
        raise ValueError(f"Invalid run_id for directory layout: {run_id!r}")
    return run_id


def load_jsonl(path: Path) -> list[Event]:
    """Load Event v1 records from a JSONL file."""
    if not path.exists():
        return []
    events: list[Event] = []
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            stripped = line.strip()
            if stripped:
                events.append(Event.model_validate_json(stripped))
    return events


def load_run_events(run_dir: Path, *, run_id: str | None = None) -> list[Event]:
    """Load trace and audit events from a run directory sorted by (run_id, seq)."""
    events = load_jsonl(run_dir / TRACE_FILENAME) + load_jsonl(run_dir / AUDIT_FILENAME)
    if run_id is not None:
        events = [event for event in events if event.run_id == run_id]
    return sorted(events, key=lambda event: (event.run_id, event.seq))


class EventLog:
    """In-memory and optional JSONL event sink with sanitization and per-run sequencing."""

    def __init__(self, output_dir: Path | str | None = None, *, group_by_run: bool = False) -> None:
        self.events: list[Event] = []
        self.output_dir: Path | None = Path(output_dir) if output_dir is not None else None
        self.group_by_run: bool = group_by_run
        self._seq_by_run: dict[str, int] = {}
        self._seed_sequences()

    def _seed_sequences(self) -> None:
        if self.output_dir is None or not self.output_dir.exists():
            return
        dirs = (
            [entry for entry in self.output_dir.iterdir() if entry.is_dir()]
            if self.group_by_run
            else [self.output_dir]
        )
        for directory in dirs:
            for existing in load_run_events(directory):
                prev = self._seq_by_run.get(existing.run_id, 0)
                if existing.seq > prev:
                    self._seq_by_run[existing.run_id] = existing.seq

    def _run_dir(self, run_id: str | None = None) -> Path | None:
        if self.output_dir is None:
            return None
        if not self.group_by_run:
            return self.output_dir
        safe_run_id = _validate_run_dir_name(run_id)
        target = self.output_dir / safe_run_id
        if target.resolve().parent != self.output_dir.resolve():
            raise ValueError(f"Invalid run_id for directory layout: {run_id!r}")
        return target

    def trace_path(self, run_id: str | None = None) -> Path | None:
        """Return the trace JSONL path when disk persistence is enabled."""
        run_dir = self._run_dir(run_id)
        return run_dir / TRACE_FILENAME if run_dir is not None else None

    def audit_path(self, run_id: str | None = None) -> Path | None:
        """Return the audit JSONL path when disk persistence is enabled."""
        run_dir = self._run_dir(run_id)
        return run_dir / AUDIT_FILENAME if run_dir is not None else None

    def emit(self, event: Event) -> None:
        """Sanitize, assign strictly monotonic per-run seq, store in memory, and flush to JSONL."""
        if not isinstance(event, Event):
            event = Event.model_validate(event)
        target = (
            self.trace_path(event.run_id)
            if event.channel == "trace"
            else self.audit_path(event.run_id)
        )
        clean_details = sanitize_details(event.details)
        seq = self._seq_by_run.get(event.run_id, 0) + 1
        clean = Event.model_validate(
            {
                **event.model_dump(mode="python"),
                "seq": seq,
                "details": clean_details,
            }
        )
        self._seq_by_run[clean.run_id] = seq
        self.events.append(clean)
        if target is not None:
            target.parent.mkdir(parents=True, exist_ok=True)
            line = json.dumps(clean.model_dump(mode="json"), ensure_ascii=False)
            with target.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
                handle.flush()

    def events_for(
        self,
        run_id: str | None = None,
        *,
        channel: Literal["trace", "audit"] | None = None,
        call_id: str | None = None,
        request_id: str | None = None,
    ) -> list[Event]:
        """Filter stored events by run_id, channel, call_id, and/or request_id."""
        result = self.events
        if run_id is not None:
            result = [event for event in result if event.run_id == run_id]
        if channel is not None:
            result = [event for event in result if event.channel == channel]
        if call_id is not None:
            result = [event for event in result if event.call_id == call_id]
        if request_id is not None:
            result = [event for event in result if event.request_id == request_id]
        return list(result)


def tool_event(
    session: Session,
    *,
    call_id: str,
    name: str,
    args: Mapping[str, Any],
    ok: bool,
    level: int = 0,
    actor_id: str = "gateway",
    role: str | None = None,
    request_id: str | None = None,
    approval_decision: str | None = None,
    error: str | None = None,
    result_summary: Mapping[str, Any] | None = None,
) -> Event:
    """Build a standard Event v1 audit record for a tool dispatch."""
    details: dict[str, Any] = {
        "name": name,
        "args": dict(args),
        "level": level,
        "role": role,
        "approval_decision": approval_decision,
        "ok": ok,
        "error": error,
    }
    if result_summary is not None:
        details["result_summary"] = dict(result_summary)
    return Event(
        run_id=session.run_id,
        seq=1,
        at=session.as_of,
        channel="audit",
        event="tool",
        call_id=call_id,
        request_id=request_id,
        actor_id=actor_id,
        details=details,
    )


def blocked_event(
    session: Session,
    *,
    actor_id: str,
    reason: str,
    target: str | None = None,
    call_id: str | None = None,
    request_id: str | None = None,
    details: Mapping[str, Any] | None = None,
) -> Event:
    """Build a standard Event v1 audit record when a request or action is blocked."""
    payload: dict[str, Any] = dict(details or {})
    payload["reason"] = reason
    if target is not None:
        payload["target"] = target
    return Event(
        run_id=session.run_id,
        seq=1,
        at=session.as_of,
        channel="audit",
        event="blocked",
        call_id=call_id,
        request_id=request_id,
        actor_id=actor_id,
        details=payload,
    )


def injection_filtered_event(
    session: Session,
    *,
    source: str,
    actor_id: str = "gateway",
    call_id: str | None = None,
    note_redacted: bool = True,
    details: Mapping[str, Any] | None = None,
) -> Event:
    """Build a standard Event v1 audit record when untrusted instructions are stripped."""
    payload: dict[str, Any] = dict(details or {})
    payload["source"] = source
    payload["note_redacted"] = note_redacted
    return Event(
        run_id=session.run_id,
        seq=1,
        at=session.as_of,
        channel="audit",
        event="injection_filtered",
        call_id=call_id,
        request_id=None,
        actor_id=actor_id,
        details=payload,
    )


def approval_event(
    session: Session,
    *,
    request_id: str,
    actor_id: str,
    role: Literal["staff", "manager"],
    decision: Literal["approve", "reject", "revise"],
    details: Mapping[str, Any] | None = None,
) -> Event:
    """Build a standard Event v1 audit record for a staff or manager approval decision."""
    payload: dict[str, Any] = dict(details or {})
    payload["decision"] = decision
    payload["role"] = role
    return Event(
        run_id=session.run_id,
        seq=1,
        at=session.as_of,
        channel="audit",
        event="approval",
        call_id=None,
        request_id=request_id,
        actor_id=actor_id,
        details=payload,
    )


def graph_event(
    session: Session,
    *,
    event: str,
    actor_id: str = "agent",
    call_id: str | None = None,
    request_id: str | None = None,
    details: Mapping[str, Any] | None = None,
) -> Event:
    """Build a standard Event v1 trace record for graph steps, model calls, or handoffs."""
    return Event(
        run_id=session.run_id,
        seq=1,
        at=session.as_of,
        channel="trace",
        event=event,
        call_id=call_id,
        request_id=request_id,
        actor_id=actor_id,
        details=dict(details or {}),
    )
