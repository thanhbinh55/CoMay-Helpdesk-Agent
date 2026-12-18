"""Small deterministic model for the sample store. The harness still owns every tool and write."""

import json
import re

from gomay.contracts.agent import Step, Triage
from gomay.harness.types import Message, ModelReply
from gomay.knowledge.concepts import SYMPTOMS, find_concepts
from gomay.knowledge.text import find_skus, normalise
from gomay.models.base import ModelInfo
from gomay.models.scripted import call, say

from .policy import requested_writes
from .triage import find_order_ids


def classify_sample(text: str) -> Triage:
    words = normalise(text)
    orders, skus = find_order_ids(text), find_skus(text)
    actions = requested_writes(text)
    when = "always"
    if len(orders) > 1 and actions:
        return Triage(
            intent="return_request",
            order_id=None,
            sku=None,
            phone=None,
            steps=[Step(when="always", op="clarify")],
        )

    if actions:
        op, when = next(iter(actions.items()))
        intent = "ticket" if op == "ticket" else "return_request"
    elif re.search(r"\b(ton kho|con hang|con bao nhieu)\b", words):
        intent, op = "stock", "read_stock"
    elif orders and re.search(
        r"\b(trang thai|tinh trang|toi dau|dang giao|den dau|da giao)\b", words
    ):
        intent, op = "order_status", "read_order"

    elif re.search(r"\b(doi|hoan|bao hanh|chinh sach|tuong thich|van chuyen)\b", words):
        intent, op = "policy", "explain_refund" if "hoan" in words else "explain_policy"
    elif re.search(r"\b(loi|ket phim|hong|ho tro)\b", words) or find_concepts(text, SYMPTOMS):
        intent, op = "support", "troubleshoot"
    elif orders or "don" in words.split():
        intent, op = "order_status", "read_order"
    elif skus:
        intent, op = "stock", "read_stock"
    else:
        intent, op = "other", "clarify"
    steps = [Step(when=when, op=op)]
    if op == "exchange" and when == "in_stock" and "hoan" in words:
        steps.append(Step(when="out_of_stock", op="explain_refund"))
    return Triage(
        intent=intent,
        order_id=orders[0] if orders else None,
        sku=next(iter(skus), None),
        phone=None,
        steps=steps,
    )


class OfflineModel:
    info = ModelInfo("offline")

    def complete(
        self, system, messages, *, response_schema=None, tools=(), allow_tools=True, **kwargs
    ) -> ModelReply:
        if response_schema and response_schema["name"] == "triage":
            text = messages[0].content.partition("Tin nhắn mới nhất:\n")[2]
            return say(classify_sample(text).model_dump_json())
        if not tools:
            # Optional model-based extraction is unavailable offline.
            return say("{}")
        start = max((i for i, m in enumerate(messages) if m.from_customer), default=-1)
        if start < 0:
            return say("Bạn cần hỗ trợ gì?")
        results = {}
        for m in messages[start + 1 :]:
            if m.role == "tool":
                data = json.loads(m.content.split("\n[harness]")[0])
                if not data.get("ok"):
                    return say(data.get("hint") or "Chưa xác minh được dữ liệu.")
                results.update(data)
        if results.get("verified"):
            return say(f"Mã giao dịch {results['receipt']['record_id']}.")
        if not allow_tools:
            return say("Mình cần kiểm tra thêm thông tin.")
        return self._respond(messages[start], results)

    @staticmethod
    def _respond(message: Message, data: dict) -> ModelReply:
        ctx = message.context
        text = message.content
        order_id = ctx.get("order_id")
        op = ctx["steps"][0]["op"]
        order = data.get("order")
        sku = order["sku"] if order else ctx.get("sku")
        if ctx.get("cancelled_requests") and not requested_writes(text):
            return say("Đã hủy yêu cầu đang chờ duyệt.")
        if op == "clarify" and len(find_order_ids(text)) > 1:
            return say("Bạn muốn xử lý đơn nào trước?")

        if (
            op == "clarify"
            and ctx["intent"] == "other"
            and not ctx.get("customer_preferences")
            and not ctx.get("memory_changed")
        ):
            words = normalise(text)
            if re.search(r"\b(cam on|cam on nhe|thanks|thank you)\b", words):
                return say("Rất vui được hỗ trợ bạn!")
            if words in {"hi", "hello", "chao", "xin chao", "chao shop", "shop oi"}:
                return say("Chào bạn! Bạn cần mình hỗ trợ gì hôm nay?")
            return say(
                "Mình hỗ trợ đơn hàng, chính sách và lỗi bàn phím của Gõ Mây. Bạn đang gặp vấn đề gì?"
            )

        if order_id and not order:
            return call(("get_order_status", {"order_id": order_id}))
        if op in {"read_order", "exchange", "refund", "ticket"} and not order:
            return say("Bạn cho mình mã đơn hàng nhé?")
        if op == "read_order":
            status = {
                "delivered": "đã giao",
                "in_transit": "đang vận chuyển",
                "processing": "đang xử lý",
                "exchanged": "đã đổi hàng",
                "refunded": "đã hoàn tiền",
            }[order["status"]]
            return say(f"Đơn {order_id} ({sku}) {status} ({order['status']}).")
        if op in {"read_stock", "exchange"}:
            if not sku:
                return say("Bạn muốn kiểm tra mẫu nào?")
            if "available" not in data:
                return call(("check_stock", {"sku": sku}))
            if op == "read_stock":
                return say(f"{sku} còn {data['available']} sản phẩm.")
            if not data["available"]:
                if not any(s["op"] == "explain_refund" for s in ctx["steps"]):
                    return say(f"{sku} đã hết hàng.")
                op = "explain_refund"
        if op == "ticket":
            return call(("create_ticket", {"order_id": order_id, "subject": text[:120]}))
        if op in {"exchange", "refund", "explain_refund", "explain_policy"}:
            if "passages" not in data:
                query = {
                    "exchange": "Đổi hàng cùng mã SKU",
                    "refund": "Hoàn tiền",
                    "explain_refund": "Hoàn tiền",
                }.get(op, text)
                return call(("search_policy", {"query": query, "sku": sku}))
            if op in {"exchange", "refund"}:
                args = {"sku": sku} if op == "exchange" else {"amount_vnd": order["paid_vnd"]}
                return call(("apply_return", {"action": op, "order_id": order_id, **args}))
            passages = data["passages"]
            if op == "explain_refund":
                passages = [p for p in passages if p["chunk_id"].startswith("hoan-tien#")]
            if not passages:
                return say("Mình chưa tìm thấy quy định phù hợp.")
            source = passages[0]
            prefix = f"{sku} hết hàng. " if data.get("available") == 0 else ""
            return say(f"{prefix}{source['content']} [{source['chunk_id']}]")
        if op == "troubleshoot":
            if "say" in data:
                return say(data["say"])
            return call(("support_step", {"sku": sku, "report": text[:600]}))
        if ctx.get("memory_changed"):
            return say("Mình đã cập nhật sở thích của bạn.")
        if ctx.get("customer_preferences"):
            return say(ctx["customer_preferences"][0])
        return say("Chào bạn! Mình có thể giúp gì cho bạn hôm nay?")
