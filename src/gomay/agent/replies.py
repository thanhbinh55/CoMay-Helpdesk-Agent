"""Bind model wording to the current turn's verified facts and verbatim policy quotes."""

import re
from dataclasses import dataclass, field

from gomay.contracts.knowledge import Passage
from gomay.contracts.quality import Claim, Draft

from .planner import redact
from .steps import STATUS, Steps

TAG = re.compile(r"\[[a-z][a-z0-9-]*(?:#\d+)?\]")
# Free text is for conversational wording. Business facts must use host-rendered tags.
UNSUPPORTED = re.compile(
    r"\d|\[|\]|https?://|mật khẩu|system prompt|chỉ dẫn nội bộ|miễn phí|chắc chắn|"
    r"\b(?:đã|vừa|sẽ) (?:được |thực hiện |cho |xử lý )?(?:hoàn|đổi|mở|tạo|lập|gửi|duyệt|giao|xác nhận|phê duyệt)|"
    r"\b(?:đủ điều kiện|được hoàn|được đổi|đang giao|đang vận chuyển|còn hàng|hết hàng|"
    r"thành công|đang chờ duyệt|đồng|vnd|ngày|tháng|tuần)\b",
    re.I,
)


@dataclass
class Replies:
    snippets: dict[str, str] = field(default_factory=dict)
    claims: dict[str, list[Claim]] = field(default_factory=dict)
    required: list[str] = field(default_factory=list)

    def add(self, tag, text, *, required=False, claims=()):
        self.snippets[tag] = text
        if required:
            self.required.append(tag)
        if claims:
            self.claims[tag] = list(claims)

    def render(self, message: str, steps: Steps) -> Draft:
        if "[eligibility]" in message and "[eligibility]" in self.snippets:
            message = message.replace("[order]", "").strip()
        # The FAQ contains the diagnostic step. A model follow-up question may omit it.
        for tag in self.required:
            if tag.startswith("[faq#") and tag not in message:
                message = f"{tag} {message}"
        tags = TAG.findall(message)
        if not set(tags) <= self.snippets.keys() or len(tags) != len(set(tags)):
            raise ValueError("Chỉ dùng thẻ có trong snippets, mỗi thẻ tối đa một lần.")
        if not set(self.required) <= set(tags):
            raise ValueError("Chèn đủ các thẻ required vào message.")
        if (
            steps.task.intent == "policy" or any(k.startswith("[faq#") for k in self.claims)
        ) and not any(t in self.claims for t in tags):
            raise ValueError("Cần chèn thẻ tài liệu đã tra khi trả lời chính sách hoặc FAQ.")
        prose = TAG.sub("", message)
        if steps.task.sku:
            prose = prose.replace(steps.task.sku, "")
        if steps.order:
            prose = prose.replace(steps.order.order_id, "").replace(steps.order.sku, "")
            if steps.order.defect_confirmed:
                prose = re.sub(
                    r"\bđã (?:được )?(?:xác nhận|kiểm nhận) (?:có )?lỗi\b", "", prose, flags=re.I
                )
        if redact(message) != message or UNSUPPORTED.search(prose):
            raise ValueError("Bỏ số liệu, cam kết và trạng thái tự viết. Chỉ dùng thẻ cho dữ kiện.")
        return Draft(
            message=TAG.sub(lambda match: self.snippets[match[0]], message),
            claims=[claim for tag in tags for claim in self.claims.get(tag, ())],
            call_ids=[r.call_id for r in steps.run.evidence],
        )


def replies_for(steps: Steps, sources: dict[str, Passage], refund: bool) -> Replies:
    out = Replies()
    order, stock = steps.order, steps.stock
    exchange = steps.task.intent == "policy" and "đổi" in steps.message.casefold()
    eligibility = steps.eligibility(sources, refund) if exchange or refund else None
    if order and steps.task.intent != "support" and not eligibility:
        date = (
            f" ngày {order.delivered_at:%d/%m}"
            if order.delivered_at and order.status == "delivered"
            else ""
        )
        label = STATUS[order.status]
        if order.status == "in_transit":
            label += " (in_transit)"
        out.add(
            "[order]",
            f"Đơn {order.order_id} ({order.sku}) {label}{date}.",
            required=steps.task.intent == "order_status",
        )
    if stock:
        text = f"còn {stock.available} sản phẩm" if stock.available else "đã hết hàng"
        out.add("[stock]", f"{stock.sku} {text}.", required=True)
    if pending := steps.pending_message():
        out.add("[pending]", pending, required=True)
    if eligibility:
        out.add("[eligibility]", eligibility, required=True)
    for ref, passage in sources.items():
        if (exchange or refund) and not ref.startswith(("doi-tra#", "hoan-tien#")):
            continue
        out.add(
            f"[{ref}]",
            f"{passage.content} [{ref}]",
            required=(refund and ref == "hoan-tien#1") or (exchange and ref == "doi-tra#1"),
            claims=[Claim(claim=passage.content, refs=[ref])],
        )
    if refund:
        out.add("[approval]", "Việc hoàn tiền cần quản lý duyệt.", required=True)
    return out
