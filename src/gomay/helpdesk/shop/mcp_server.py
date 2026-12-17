"""Five stdio tools on MCPServer (FastMCP in SDK v1). The parent owns this private pipe."""

import argparse

from mcp.server.mcpserver import Context, Extension, MCPServer, MethodBinding
from mcp.types import CallToolResult, TextContent, Tool

from gomay.contracts.agent import Session
from gomay.contracts.shop import Approval

from .business import Refused
from .service import ShopService
from .specs import CALL, TOOL_SPECS
from .store import ShopStore
from .wire import AUDIT, CONTEXT, CONTROL, EVIDENCE, WRITE, Control, HostContext, Reply


def _service(store: ShopStore, events: list[dict]) -> ShopService:
    return ShopService(
        store, lambda query, sku: [], lambda e: events.append(e.model_dump(mode="json"))
    )


class StaffChannel(Extension):
    """The private host uses a separate request method, never an extra model tool."""

    identifier = "vn.gomay/shop"

    def __init__(self, store: ShopStore):
        self.store = store

    def methods(self):
        return [MethodBinding(CONTROL, Control, self.handle)]

    async def handle(self, ctx, params: Control) -> Reply:
        events = []
        service = _service(self.store, events)
        data = params.payload
        action = params.action
        try:
            if action == "propose":
                result = service.propose(
                    Session.model_validate(data["session"]),
                    WRITE.validate_python(data["call"]),
                    EVIDENCE.validate_python(data["evidence"]),
                )
            elif action == "record_decision":
                result = service.record_decision(
                    Session.model_validate(data["session"]),
                    Approval.model_validate(data["approval"]),
                )
            elif action == "reset_fixture":
                result = service.reset_fixture(data["case_id"], data["fault"])
            elif action == "snapshot":
                return Reply(data=service.snapshot(), events=events)
            elif action == "pending":
                return Reply(
                    data=[p.model_dump(mode="json") for p in service.pending()], events=events
                )
            else:
                method = {
                    "proposal": service.proposal,
                    "decision": service.decision,
                    "cancel": service.cancel,
                }[action]
                result = method(data["request_id"])
            return Reply(data=result.model_dump(mode="json") if result else None, events=events)
        except Refused as exc:
            return Reply(error=exc.code, events=events)


class ShopServer(MCPServer):
    """Use the same schema and parser on both sides, including the return union."""

    def __init__(self, store: ShopStore):
        super().__init__("gomay-shop", extensions=[StaffChannel(store)], log_level="WARNING")
        self.store = store

    async def list_tools(self) -> list[Tool]:
        return [
            Tool(name=spec.name, description=spec.description, input_schema=spec.parameters)
            for spec in TOOL_SPECS.values()
            if spec.name != "search_policy"
        ]

    async def call_tool(
        self, name: str, arguments: dict, context: Context | None = None
    ) -> CallToolResult:
        meta = context.request_context.meta if context else None
        try:
            if name == "search_policy":
                raise ValueError
            host = HostContext.model_validate((meta or {}).get(CONTEXT))
            call = CALL.validate_python(
                {"name": name, "call_id": host.call_id, "args": arguments}, strict=True
            )
        except ValueError:
            return CallToolResult(
                content=[TextContent(type="text", text="Phiên hoặc đối số không hợp lệ.")],
                is_error=True,
            )
        events = []
        result = _service(self.store, events).dispatch(
            host.session, call, host.proposal, host.approval
        )
        return CallToolResult(
            content=[TextContent(type="text", text=result.model_dump_json())],
            structured_content=result.model_dump(mode="json"),
            meta={AUDIT: events},
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Máy chủ công cụ Gõ Mây qua stdio.")
    parser.add_argument("--db", required=True)
    args = parser.parse_args()
    ShopServer(ShopStore(args.db)).run(transport="stdio")


if __name__ == "__main__":
    main()
