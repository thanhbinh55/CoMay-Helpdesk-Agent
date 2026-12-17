"""One contract-derived catalogue for the planner, gateway and MCP server."""

from dataclasses import dataclass

from pydantic import TypeAdapter

from gomay.contracts.shop import (
    ExchangeArgs,
    OperationArgs,
    OrderArgs,
    RefundArgs,
    SearchArgs,
    StockArgs,
    TicketArgs,
    ToolCall,
    ToolName,
)

CALL = TypeAdapter(ToolCall)


@dataclass(frozen=True)
class ToolSpec:
    name: ToolName
    level: int
    description: str
    parameters: dict
    example: dict


def _spec(name, level, description, args_type, **example) -> ToolSpec:
    adapter = TypeAdapter(args_type)
    args = adapter.validate_python(example)
    schema = adapter.json_schema()
    if "anyOf" in schema:
        schema["type"] = "object"
    return ToolSpec(name, level, description, schema, args.model_dump(mode="json"))


TOOL_SPECS = {
    spec.name: spec
    for spec in (
        _spec(
            "get_order_status",
            0,
            "Tra đơn của khách hiện tại khi có mã đơn. Không dùng để tra kho hoặc đơn của người khác.",
            OrderArgs,
            order_id="GM1024",
        ),
        _spec(
            "check_stock",
            0,
            "Tra số lượng hiện có khi biết mã hàng. Không suy ra tồn kho từ lỗi tra cứu.",
            StockArgs,
            sku="KB68",
        ),
        _spec(
            "search_policy",
            0,
            "Tìm quy định và cách xử lý lỗi theo câu hỏi. Không dùng để tra đơn hoặc tồn kho.",
            SearchArgs,
            query="Đổi trong bao lâu?",
            sku=None,
        ),
        _spec(
            "get_operation",
            0,
            "Đối soát sau khi ghi hoặc mất phản hồi. Không coi lỗi tra cứu là chưa ghi.",
            OperationArgs,
            request_id="R24",
        ),
        _spec(
            "create_ticket",
            2,
            "Đề nghị mở phiếu khi khách yêu cầu hỗ trợ. Không dùng cho câu hỏi thông thường hoặc để đổi hàng.",
            TicketArgs,
            subject="Cáp lỗi",
            order_id="GM1025",
        ),
        _spec(
            "apply_return",
            3,
            "Đề nghị đổi cùng mã hoặc hoàn đủ tiền khi khách yêu cầu rõ ràng. Không dùng khi khách chỉ hỏi chính sách. Khi đổi để amount_vnd trống, khi hoàn để sku trống.",
            RefundArgs | ExchangeArgs,
            order_id="GM1024",
            action="refund",
            amount_vnd=890000,
            sku=None,
        ),
    )
}


def model_tools() -> list[dict]:
    """Keep host authority and business identifiers out of model-controlled writes."""
    return [
        {"name": spec.name, "description": spec.description, "parameters": spec.parameters}
        for spec in TOOL_SPECS.values()
    ]
