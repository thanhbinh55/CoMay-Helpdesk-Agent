"""Host-only MCP metadata and lifecycle messages, separate from tool arguments."""

from typing import Literal

from mcp.types import RequestParams, Result
from pydantic import TypeAdapter

from gomay.contracts.agent import Session
from gomay.contracts.base import Contract
from gomay.contracts.shop import Approval, Proposal, ToolResult, WriteCall

CONTEXT = "vn.gomay/session"
AUDIT = "vn.gomay/audit"
CONTROL = "vn.gomay/shop/control"
RESULT = TypeAdapter(ToolResult)
WRITE = TypeAdapter(WriteCall)
EVIDENCE = TypeAdapter(list[ToolResult])


class HostContext(Contract):
    session: Session
    call_id: str
    proposal: Proposal | None
    approval: Approval | None


class Control(RequestParams):
    action: Literal[
        "propose",
        "record_decision",
        "proposal",
        "decision",
        "pending",
        "cancel",
        "reset_fixture",
        "snapshot",
    ]
    payload: dict


class Reply(Result):
    data: dict | list | None = None
    events: list[dict]
    error: str | None = None
