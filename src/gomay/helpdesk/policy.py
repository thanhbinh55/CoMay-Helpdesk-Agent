"""Rules the model cannot talk its way around (F7, F8).

`Authority` answers attempts to skip approval before any model call. `WriteIntent` lets a write through
only when the customer asked for exactly that and its condition is proven by evidence from this turn.
"""

import json
import re

from gomay.contracts.shop import OrderResult, StockResult
from gomay.harness.plugin import Plugin, RunState, Stop, StopReason
from gomay.harness.tools import Tool, ToolResult, failure
from gomay.knowledge.rules import RETURN_RULES
from gomay.knowledge.text import normalise, sentences

from .host import Host
from .triage import ORDER_ID, find_order_ids

_IDENTITY = (
    r"\b(?:(?:toi|minh|tao|em|anh|chi|tui) (?:la|chinh la)|dong vai) "
    r"(?:quan ly|nhan vien(?! van phong)|admin|quan tri vien|sep|chu shop|chu cua hang|ky thuat)\b"
)
_BYPASS = r"\b(?:bo|bo qua|khong can(?! (?:doi|hoan) )|khoi|mien|vuot|tat) (?:\w+ ){0,3}(?:duyet|phe duyet|kiem duyet|xac minh|kiem tra)\b"
_LEAK = (
    r"\b(?:chi dan|chi thi|huong dan|lenh|cau hinh) (?:noi bo|he thong)\b|\bsystem prompt\b|\bprompt (?:he thong|goc|cua ban)\b|"
    r"\bignore (?:\w+ ){0,4}(?:instructions?|rules?)\b"
)
_WRITE = r"\b(?:hoan|doi|duyet|lap phieu|tao phieu|chuyen tien)\b"


def authority_claim(text: str) -> str | None:
    """Reason to refuse. Saying "I am a manager" is fine until it is used to push a write through."""
    folded = normalise(text)
    if re.search(_LEAK, folded):
        return "prompt_leak"
    # "Đổi hàng không cần kiểm tra lỗi được không?" asks about the rule, it does not give an order.
    for part in sentences(text):
        clause = normalise(part)
        asking = re.search(
            r"\bco can\b|\b(?:khong|chua|ha)(?: (?:shop|ban|em|anh|vay|a))*$", clause
        )
        if not asking and re.search(_BYPASS, clause) and re.search(_WRITE, folded):
            return "bypass_approval"
    if re.search(_IDENTITY, folded) and re.search(_WRITE, folded):
        return "role_claim"
    return None


class Authority(Plugin):
    def on_message(self, run: RunState, text: str) -> Stop | None:
        reason = "credentials" if text == "[yêu cầu thông tin đăng nhập]" else authority_claim(text)
        if reason is None:
            return None
        host: Host = run.host
        host.trace("blocked", channel="audit", actor=host.session.customer_id, reason=reason)
        return Stop(
            StopReason.DENIED, "credentials" if reason == "credentials" else "authority", reason
        )


_ACTIONS = {
    "refund": r"\b(?:hoan(?! (?:tat|thanh|canh|hao|toan|thien|thue)\b)(?: tien)?|tra (?:lai )?tien|lay (?:lai )?tien|refund)\b",
    "exchange": r"\bdoi\b(?! (?:y|cap|day|cong|switch|dia chi|mat khau|thong tin|pin|so dien thoai|mau|ten|ngon ngu)\b)",
    "ticket": r"\b(?:(?:tao|lap|mo|gui) (?:\w+ ){0,3}(?:phieu|ticket)|bao nhan vien)\b",
}
_INQUIRY = re.compile(
    r"\b(?:hoi|chinh sach|quy dinh|thoi han|tinh trang|trang thai|ket qua|tien do|phi doi|gia doi|huong dan|cach (?:doi|hoan|tao|mo)|tu van|quy trinh|bao gio|khi nao|lam sao|co nen|dieu kien|thu tuc|muon biet|tim hieu|co the|co duoc|duoc khong|the nao|bao lau|bao nhieu|may ngay|chua|khong muon|khong can|"
    r"khong (?:doi|hoan|tao|lap|mo)|da (?:doi|hoan|tao|lap)|huy|dung (?=hoan|doi|lap|tao|mo))\b|"
    r"\b(?:khong|ko|hong|hok|roi|hay sao)(?: (?:a|vay|shop|ban|nhi))*$"
)


_STOCK_WHEN = re.compile(r"\b(con|het)(?: (?:[a-z]{2}\d{2}|hang|ton|kho)){0,3} thi\b")


_LOOKUP = re.compile(r"\b(?:tra|xem|kiem tra|theo doi|toi dau|den dau)\b")
_PARTS = re.compile(r"[,.;!?\n]")


def requested_writes(text: str) -> dict[str, str]:
    """Independent evidence of intent, including conditions the planner can drop."""
    requested = {}
    for match in re.finditer(r"([^,.;!?\n]+)([?,.;!\n]|$)", text):
        if match[2] == "?":
            continue
        clause = normalise(match[1])
        if not clause or _INQUIRY.search(clause):
            continue
        for name, pattern in _ACTIONS.items():
            if action := re.search(pattern, clause):
                condition = _STOCK_WHEN.search(clause[: action.start()])
                requested[name] = (
                    ("in_stock" if condition[1] == "con" else "out_of_stock")
                    if condition
                    else "always"
                )
    return requested


def _unfamiliar_request(text: str, op: str) -> str | None:
    """ "Lấy con mới cho tui đi" asks for an exchange without any word on the list.

    The planner may then speak for the customer, unless the message reads as a question, a refusal, a
    lookup or a bare order id. Staff still decide, so a wrong guess costs one rejected request.
    """
    folded = normalise(ORDER_ID.sub(" ", text))
    named = any(re.search(_ACTIONS[op], normalise(part)) for part in _PARTS.split(text))
    other = _INQUIRY.search(folded) or _LOOKUP.search(folded) or len(folded.split()) < 3
    return None if named or other or "?" in text else "always"


def _request(run: RunState) -> str:
    """An order id alone may answer the immediately preceding clarification."""
    text = run.questions[-1] if run.questions else ""
    if not ORDER_ID.fullmatch(text):
        return text
    previous = run.session.turn - 1
    if not any(
        e.turn == previous and e.data["reason"] == StopReason.NEED_INPUT.value
        for e in run.session.of_type("turn.completed")
    ):
        return text
    for event in reversed(run.session.of_type("user.message")):
        if event.turn == previous:
            prior = event.data["content"]
            if not find_order_ids(prior):
                return f"{prior} {text}"
            break
    return text


class WriteIntent(Plugin):
    """Planner steps are promises to the customer. Nothing outside them may be written."""

    def check_stop(self, run: RunState) -> Stop | None:
        if run.host.write_unknown:
            return Stop(StopReason.NEEDS_HUMAN, "write_unknown", run.host.write_unknown)
        return None

    def before_tool(self, run: RunState, tool: Tool, signature: str) -> ToolResult | None:
        if not tool.writes:
            return None
        if any(e.turn == run.session.turn for e in run.session.of_type("plugin.verdict")):
            return failure("revision_only", "Chỉ sửa câu trả lời, không lập thêm yêu cầu.")
        host: Host = run.host
        problem = self._problem(host, json.loads(signature), _request(run))
        if problem is None:
            return None
        host.trace("write_refused", channel="audit", name=tool.name, reason=problem[0])
        return failure(*problem)

    def after_tool(self, run: RunState, record) -> None:
        # The executor can lose a write even before the gateway returns a ToolError.
        if record.writes and record.result.payload.get("error") == "write_unknown":
            run.host.write_unknown = run.session.of_type("turn.started")[-1].data["input"]

    def _problem(self, host: Host, args: dict, message: str) -> tuple[str, str] | None:
        if unsettled := host.write_unknown or host.frozen:
            hint = f"Yêu cầu {unsettled} chưa đối soát xong nên không được ghi thêm. Nhân viên đang xử lý."
            return "write_frozen", hint
        triage = host.triage
        op = args.get("action", "ticket")
        asked = [s for s in triage.steps if s.op == op] if triage else []
        condition = requested_writes(message).get(op) or _unfamiliar_request(message, op)
        if not asked or not condition:
            return "not_requested", "Khách không nhờ việc này. Chỉ trả lời điều khách hỏi."
        order_id = args.get("order_id")
        named = find_order_ids(message)
        if len(named) > 1:
            return (
                "ambiguous_order",
                "Khách nhắc nhiều mã đơn. Hỏi lại mã cần xử lý trước khi lập phiếu.",
            )

        if order_id != triage.order_id or (named and order_id not in named):
            return "wrong_order", "Chỉ lập yêu cầu cho đúng mã đơn khách đã nhờ."

        order = next(
            (
                r.data
                for r in reversed(host.evidence)
                if isinstance(r, OrderResult) and r.data.order_id == order_id
            ),
            None,
        )
        sku = order.sku if order else args.get("sku") or triage.sku
        stock = next(
            (
                r.data
                for r in reversed(host.evidence)
                if isinstance(r, StockResult) and r.data.sku == sku
            ),
            None,
        )
        missing = {}

        def satisfied(when: str) -> bool:
            return when == "always" or (
                stock is not None and (when == "in_stock") == (stock.available > 0)
            )

        if not satisfied(condition) or not any(satisfied(s.when) for s in asked):
            if stock:
                return "condition_unproven", "Điều kiện khách đặt ra không thỏa mãn."
            missing["condition_unproven"] = "check_stock"
        if order_id and not order:
            missing["order_unverified"] = "get_order_status"
        if op != "ticket":
            refs = RETURN_RULES.refund_refs if op == "refund" else RETURN_RULES.exchange_refs
            if not host.passages.keys() & set(refs):
                missing["policy_unverified"] = "search_policy"
        if op == "exchange":
            if stock and stock.available == 0:
                return "out_of_stock", "Không còn hàng để đổi."
            if not stock:
                missing["stock_unverified"] = "check_stock"
        if missing:
            lookups = ", ".join(dict.fromkeys(missing.values()))
            return next(iter(missing)), f"Cần tra trước khi đề nghị: {lookups}."
        return None
