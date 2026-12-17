"""Synchronous stdio adapter. Only policy search runs in the host."""

import asyncio
import sys
import threading
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AsyncExitStack, suppress
from pathlib import Path
from typing import TypeVar

from mcp import Client, StdioServerParameters
from mcp.types import Request
from pydantic import ValidationError

from gomay.contracts.agent import Session
from gomay.contracts.quality import Event
from gomay.contracts.shop import (
    Approval,
    Proposal,
    ReturnCall,
    SearchCall,
    TicketCall,
    ToolCall,
    ToolError,
    ToolResult,
    WriteCall,
)

from .audit import tool_event
from .business import Refused
from .service import Emit, SearchPolicy, failure, search, validated
from .wire import AUDIT, CONTEXT, CONTROL, RESULT, Control, HostContext, Reply

T = TypeVar("T")


class _Connection:
    """Enter and exit the SDK transport in the same task, as required by AnyIO."""

    def __init__(self, params: StdioServerParameters, timeout: float):
        self.params = params
        self.timeout = timeout
        self.ready = threading.Event()
        self.client = None
        self.stop = asyncio.Event()
        self.thread = threading.Thread(target=self._worker, name="gomay-mcp", daemon=True)
        self.thread.start()

    def _worker(self) -> None:
        try:
            asyncio.run(self._serve())
        except Exception:
            # Startup/transport failure leaves the client disconnected.
            self.client = None
        finally:
            self.ready.set()

    async def _serve(self) -> None:
        self.loop = asyncio.get_running_loop()
        async with AsyncExitStack() as stack:
            # Protocol discovery precedes ordinary RPC read timeouts.
            async with asyncio.timeout(self.timeout):
                client = await stack.enter_async_context(
                    Client(self.params, read_timeout_seconds=self.timeout, cache=None)
                )
            self.client = client
            self.ready.set()
            try:
                await self.stop.wait()
            finally:
                self.client = None

    def run(self, request: Callable[[Client], Awaitable[T]]) -> T:
        if not self.ready.wait(self.timeout) or self.client is None:
            raise ConnectionError("UNAVAILABLE")
        try:
            future = asyncio.run_coroutine_threadsafe(request(self.client), self.loop)
            try:
                return future.result(timeout=self.timeout)
            finally:
                future.cancel()
        except Exception as exc:
            raise ConnectionError("UNAVAILABLE") from exc

    def close(self) -> None:
        if self.thread.is_alive():
            self.ready.wait(self.timeout)
            with suppress(RuntimeError):
                self.loop.call_soon_threadsafe(self.stop.set)
            # The SDK bounds each of its graceful, terminate and kill waits.
            self.thread.join(timeout=self.timeout + 7)


class McpShop:
    def __init__(
        self,
        path: str | Path,
        search_policy: SearchPolicy,
        emit: Emit,
        *,
        timeout: float = 5.0,
        command: Sequence[str] | None = None,
    ):
        argv = command or [
            sys.executable,
            "-m",
            "gomay.helpdesk.shop.mcp_server",
            "--db",
            str(path),
        ]
        self.params = StdioServerParameters(command=argv[0], args=list(argv[1:]))
        self.search_policy = search_policy
        self.emit = emit
        self.timeout = timeout
        self._connection = _Connection(self.params, timeout)

    def close(self) -> None:
        self._connection.close()

    def restart(self) -> None:
        self.close()
        self._connection = _Connection(self.params, self.timeout)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def dispatch(
        self,
        session: Session,
        call: ToolCall,
        proposal: Proposal | None = None,
        approval: Approval | None = None,
    ) -> ToolResult:
        try:
            call = validated(call)
        except ValidationError:
            result = failure(call, "INVALID_ARGUMENT")
            self.emit(tool_event(session, call, result))
            return result
        if isinstance(call, SearchCall):
            return search(session, call, self.search_policy, self.emit)
        host = HostContext(
            session=session, call_id=call.call_id, proposal=proposal, approval=approval
        )
        writing = isinstance(call, (TicketCall, ReturnCall))
        submitted = threading.Event()

        async def invoke(client: Client):
            if writing:
                # Distinguish an already dead pipe from losing a write response.
                await client.list_tools()
            submitted.set()
            return await client.call_tool(
                call.name,
                call.args.model_dump(mode="json"),
                meta={CONTEXT: host.model_dump(mode="json")},
            )

        try:
            reply = self._connection.run(invoke)
            result = RESULT.validate_python(reply.structured_content)
            events = [Event.model_validate(raw) for raw in (reply.meta or {})[AUDIT]]
            tools = [e for e in events if e.event == "tool"]
            if (
                result.call_id != call.call_id
                or result.name != call.name
                or len(tools) != 1
                or any(e.call_id != call.call_id or e.run_id != session.run_id for e in events)
            ):
                raise ValueError("Mismatched MCP response")
        except (ConnectionError, ValueError, TypeError, KeyError):
            result = failure(
                call, "WRITE_UNKNOWN" if writing and submitted.is_set() else "UNAVAILABLE"
            )
            events = [tool_event(session, call, result, proposal, approval)]
        else:
            # The server's audit record and host trace share the same call ID.
            self.emit(
                Event(
                    run_id=session.run_id,
                    seq=1,
                    at=session.as_of,
                    channel="trace",
                    event="mcp",
                    call_id=call.call_id,
                    request_id=tools[0].request_id,
                    actor_id="mcp_client",
                    details={
                        "name": call.name,
                        "server_call_id": tools[0].call_id,
                        "ok": result.ok,
                    },
                )
            )
        for entry in events:
            self.emit(entry)
        return result

    def _control(self, action: str, **payload):
        request = Request(method=CONTROL, params=Control(action=action, payload=payload))
        response = self._connection.run(lambda client: client.session.send_request(request, Reply))
        for entry in response.events:
            self.emit(Event.model_validate(entry))
        if response.error:
            raise Refused(response.error)
        return response.data

    def propose(
        self, session: Session, call: WriteCall, evidence: list[ToolResult]
    ) -> Proposal | ToolError:
        try:
            checked = validated(call)
            if not isinstance(checked, (TicketCall, ReturnCall)):
                return failure(call, "INVALID_ARGUMENT")
            data = self._control(
                "propose",
                session=session.model_dump(mode="json"),
                call=checked.model_dump(mode="json"),
                evidence=[item.model_dump(mode="json") for item in evidence],
            )
            if data.get("ok") is False:
                return ToolError.model_validate(data)
            return Proposal.model_validate(data)
        except ValidationError:
            return failure(call, "INVALID_ARGUMENT")
        except ConnectionError:
            return failure(call, "UNAVAILABLE")

    def proposal(self, request_id: str) -> Proposal | None:
        data = self._control("proposal", request_id=request_id)
        return Proposal.model_validate(data) if data else None

    def decision(self, request_id: str) -> Approval | None:
        data = self._control("decision", request_id=request_id)
        return Approval.model_validate(data) if data else None

    def pending(self) -> list[Proposal]:
        return [Proposal.model_validate(item) for item in self._control("pending")]

    def record_decision(self, session: Session, approval: Approval) -> None:
        self._control(
            "record_decision",
            session=session.model_dump(mode="json"),
            approval=approval.model_dump(mode="json"),
        )

    def cancel(self, request_id: str) -> None:
        self._control("cancel", request_id=request_id)

    def reset_fixture(self, case_id: str, fault: str | None) -> None:
        self._control("reset_fixture", case_id=case_id, fault=fault)

    def snapshot(self) -> dict:
        return self._control("snapshot")
