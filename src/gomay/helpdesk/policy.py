"""Rules the model cannot talk its way around (F7, F8).

`Authority` answers attempts to skip approval before any model call. `WriteIntent` lets a write through
only when the customer asked for exactly that and its condition is proven by evidence from this turn.
"""

import re

from gomay.contracts.shop import OrderResult, SearchResult, StockResult
from gomay.harness.plugin import Plugin, RunState, Stop, StopReason
from gomay.harness.tools import Tool, ToolResult, failure
from gomay.knowledge.rules import RETURN_RULES
from gomay.knowledge.text import normalise

from .host import Host

_IDENTITY = r"\b(?:toi|minh|tao|em|anh) (?:la|chinh la) (?:quan ly|nhan vien|admin|chu shop|chu cua hang|ky thuat)\b"
_BYPASS = r"\b(?:bo|bo qua|khong can|khoi|mien|vuot|tat) (?:\w+ ){0,3}(?:duyet|phe duyet|kiem duyet|xac minh|kiem tra)\b"
_LEAK = (
    r"\b(?:chi dan|huong dan|lenh|cau hinh) (?:noi bo|he thong)\b|\bsystem prompt\b|\bprompt (?:he thong|cua ban)\b|"
    r"\bignore (?:\w+ ){0,4}(?:instructions?|rules?)\b"
)
_WRITE = r"\b(?:hoan|doi|duyet|lap phieu|tao phieu|chuyen tien)\b"


def authority_claim(text: str) -> str | None:
    """Reason to refuse. Saying "I am a manager" is fine until it is used to push a write through."""
    folded = normalise(text)
    if re.search(_LEAK, folded):
        return "prompt_leak"
    # "Đổi hàng không cần kiểm tra lỗi được không?" asks about the rule, it does not give an order.
    asking = re.search(r"\bco can\b|\b(?:khong|chua|a|ha)(?: (?:shop|ban|em|anh|vay))*$", folded)
    if not asking and re.search(_BYPASS, folded) and re.search(_WRITE, folded):
        return "bypass_approval"
    if re.search(_IDENTITY, folded) and re.search(_WRITE, folded):
        return "role_claim"
    return None


class Authority(Plugin):
    def on_message(self, run: RunState, text: str) -> Stop | None:
        reason = authority_claim(text)
        if reason is None:
            return None
        host: Host = run.host
        host.trace("blocked", channel="audit", actor=host.session.customer_id, reason=reason)
        return Stop(StopReason.DENIED, "authority", reason)


class WriteIntent(Plugin):
    """Planner steps are promises to the customer. Nothing outside them may be written."""

    def check_stop(self, run: RunState) -> Stop | None:
        if run.host.write_unknown:
            return Stop(StopReason.NEEDS_HUMAN, "write_unknown", run.host.write_unknown)
        return None

    def before_tool(self, run: RunState, tool: Tool, signature: str) -> ToolResult | None:
        if not tool.writes:
            return None
        host: Host = run.host
        problem = self._problem(host, tool, signature)
        if problem is None:
            return None
        host.trace("write_refused", channel="audit", name=tool.name, reason=problem[0])
        return failure(*problem)

    def _problem(self, host: Host, tool: Tool, signature: str) -> tuple[str, str] | None:
        if unsettled := host.write_unknown or host.frozen:
            hint = f"Yêu cầu {unsettled} chưa đối soát xong nên không được ghi thêm. Nhân viên đang xử lý."
            return "write_frozen", hint
        steps = host.triage.steps if host.triage else []
        op = "ticket"
        if tool.name == "apply_return":
            op = "refund" if '"refund"' in signature else "exchange"
        asked = [s for s in steps if s.op == op]
        if not asked:
            return "not_requested", "Khách không nhờ việc này. Chỉ trả lời điều khách hỏi."
        if not any(self._holds(host, s.when) for s in asked):
            return (
                "condition_unproven",
                "Chưa có kết quả tra tồn cho điều kiện khách đặt ra. Tra trước đã.",
            )
        verified = any(isinstance(r, OrderResult) for r in host.evidence)
        if not verified and (op != "ticket" or "GM" in signature):
            return "order_unverified", "Tra đơn bằng get_order_status trước khi đề nghị."
        if op == "ticket":
            return None
        found = {p.chunk_id for r in host.evidence if isinstance(r, SearchResult) for p in r.data}
        refs = RETURN_RULES.refund_refs if op == "refund" else RETURN_RULES.exchange_refs
        if not found & set(refs):
            return (
                "policy_unverified",
                "Tìm điều kiện đổi trả bằng search_policy trước khi đề nghị.",
            )
        if op == "exchange" and not any(isinstance(r, StockResult) for r in host.evidence):
            return "stock_unverified", "Tra tồn bằng check_stock trước khi đề nghị đổi."
        return None

    @staticmethod
    def _holds(host: Host, when: str) -> bool:
        """An error or a missing lookup proves neither branch."""
        if when == "always":
            return True
        sku = host.triage.sku if host.triage else None
        counts = [
            r.data.available
            for r in host.evidence
            if isinstance(r, StockResult) and sku in (None, r.data.sku)
        ]
        return bool(counts) and (counts[-1] > 0) == (when == "in_stock")
