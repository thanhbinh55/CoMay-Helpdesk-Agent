"""Contract v1 audit builders. The host sink assigns the final sequence number."""

from gomay.contracts.agent import Session
from gomay.contracts.quality import Event
from gomay.contracts.shop import (
    Approval,
    OperationCall,
    OperationResult,
    OrderResult,
    Proposal,
    SearchResult,
    StockResult,
    ToolCall,
    ToolError,
    ToolResult,
    WriteResult,
)
from gomay.knowledge import safety

from .specs import TOOL_SPECS


def event(
    session: Session,
    name: str,
    details: dict,
    *,
    call_id: str | None = None,
    request_id: str | None = None,
    actor: str = "gateway",
) -> Event:
    return Event(
        run_id=session.run_id,
        seq=1,
        at=session.as_of,
        channel="audit",
        event=name,
        call_id=call_id,
        request_id=request_id,
        actor_id=actor,
        details=details,
    )


def _summary(result: ToolResult) -> dict:
    if isinstance(result, OrderResult):
        return {
            "order_id": result.data.order_id,
            "status": result.data.status,
            "version": result.data.version,
        }
    if isinstance(result, StockResult):
        return result.data.model_dump()
    if isinstance(result, SearchResult):
        return {"chunk_ids": [p.chunk_id for p in result.data]}
    if isinstance(result, OperationResult):
        return {"record_ids": [r.record_id for r in result.data]}
    if isinstance(result, WriteResult):
        return result.data.model_dump()
    return {}


def tool_event(
    session: Session,
    call: ToolCall,
    result: ToolResult,
    proposal: Proposal | None = None,
    approval: Approval | None = None,
) -> Event:
    args = (
        {}
        if isinstance(result, ToolError) and result.error == "INVALID_ARGUMENT"
        else call.args.model_dump(mode="json")
    )
    for key, value in args.items():
        if isinstance(value, str) and (
            safety.find_private(value) or safety.find_instruction(value)
        ):
            args[key] = "[đã lọc]"
    request_id = proposal.request_id if proposal else None
    if isinstance(call, OperationCall):
        request_id = args.get("request_id")
    return event(
        session,
        "tool",
        {
            "name": call.name,
            "args": args,
            "level": TOOL_SPECS[call.name].level,
            "role": approval.role if approval else None,
            "approval_decision": approval.decision if approval else None,
            "ok": result.ok,
            "error": result.error if isinstance(result, ToolError) else None,
            "result_summary": _summary(result),
        },
        call_id=call.call_id,
        request_id=request_id,
    )
