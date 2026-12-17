"""One model decision per graph step. The host owns tool arguments and all permissions."""

from dataclasses import dataclass, field
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, TypeAdapter

from gomay.contracts.base import Contract, OrderId, Sku
from gomay.contracts.knowledge import Passage
from gomay.contracts.quality import Draft

from .context import MAX_MODEL, StopTurn
from .planner import redact, requested_action
from .replies import Replies, replies_for
from .steps import Steps


class ReadOrder(Contract):
    action: Literal["get_order_status"]
    order_id: OrderId | None = None


class ReadStock(Contract):
    action: Literal["check_stock"]
    sku: Sku | None = None


class Search(Contract):
    action: Literal["search_policy"]
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class Propose(Contract):
    action: Literal["propose"]
    kind: Literal["ticket", "exchange", "refund"]


class Reply(Contract):
    action: Literal["answer", "ask"]
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=800)]


class Handoff(Contract):
    action: Literal["handoff"]


Read = ReadOrder | ReadStock | Search
Decision = Annotated[Read | Propose | Reply | Handoff, Field(discriminator="action")]
DECISION = TypeAdapter(Decision)
REFUND_QUERY = "hoàn đúng số tiền thực trả"
RETURNS_QUERY = "đổi trả yêu cầu trong ngày giao thành công kiểm nhận lỗi"


@dataclass
class Dialogue:
    steps: Steps
    history: list[dict]
    facts: list[dict]
    observations: list[dict] = field(default_factory=list)
    sources: dict[str, Passage] = field(default_factory=dict)
    searches: int = 0
    support: Draft | None = None

    @property
    def intent(self) -> str | None:
        return None if self.steps.read_only else requested_action(self.steps.message)

    @property
    def refund_question(self) -> bool:
        stock = self.steps.stock
        return (
            any(
                s.op == "explain_refund" and (s.when == "always" or (stock and not stock.available))
                for s in self.steps.task.steps
            )
            and not self.can_propose()
        )

    def can_propose(self) -> bool:
        steps = self.steps
        if not self.intent or not steps.order:
            return False
        return self.intent != "exchange" or bool(steps.stock and steps.stock.available)

    @property
    def needs_guide(self) -> bool:
        task = self.steps.task
        return task.intent == "support" and bool(task.sku) and not self.intent

    def needs(self) -> list[str]:
        """Only prerequisites for answering or writing. The model chooses the read sequence."""
        steps, task = self.steps, self.steps.task
        needs = []
        if task.order_id and not steps.order:
            needs.append("get_order_status")
        if (self.intent == "exchange" or task.intent == "stock") and not steps.stock:
            needs.append("check_stock")
        if self.needs_guide and not self.searches:
            needs.append("tra FAQ đúng mẫu bàn phím")
        if self.refund_question and "hoan-tien#1" not in self.sources:
            needs.append(REFUND_QUERY)
        if (task.intent == "policy" and "đổi" in steps.message.lower()) or (
            self.refund_question and steps.order
        ):
            if not {"doi-tra#1", "doi-tra#2"} <= self.sources.keys():
                needs.append(RETURNS_QUERY)
        if task.intent == "policy" and not self.sources and not needs:
            needs.append("tra tài liệu phù hợp")
        return needs

    def choices(self) -> dict:
        steps, task = self.steps, self.steps.task
        allowed = {}
        missing = self.needs()
        if any(s.op == "handoff" for s in task.steps) or not missing or self.searches >= 2:
            allowed["handoff"] = {}
        if task.order_id:
            allowed["get_order_status"] = {"order_id": task.order_id}
        if not task.order_id or steps.order:
            if task.sku or steps.order:
                allowed["check_stock"] = {"sku": steps.order.sku if steps.order else task.sku}
            if self.searches < 2:
                hints = [q for q in missing if q in {REFUND_QUERY, RETURNS_QUERY}]
                fallback = steps.message[:200] if self.needs_guide else "từ khóa tìm tài liệu"
                allowed["search_policy"] = {"query": " ".join(hints) or fallback}
            if self.can_propose():
                allowed["propose"] = {"kind": self.intent}
            elif not missing:
                if not self.needs_guide or self.sources:
                    allowed["answer"] = {"message": "lời đáp"}
                allowed["ask"] = {"message": "câu hỏi làm rõ"}
        return {name: {"action": name, **args} for name, args in allowed.items()}

    def replies(self) -> Replies:
        out = replies_for(self.steps, self.sources, self.refund_question)
        if self.support:
            out.add("[support]", self.support.message, claims=self.support.claims, required=True)
        elif self.needs_guide and len(self.sources) == 1:
            out.required.append(f"[{next(iter(self.sources))}]")
        return out

    def decide(self, *, correction: str | None = None, previous: Reply | None = None) -> Decision:
        steps, run = self.steps, self.steps.run
        allowed = (
            self.choices()
            if previous is None
            else {previous.action: {"action": previous.action, "message": "bản sửa"}}
        )
        # A prior assistant answer can contain stale inventory, citations or approval state.
        # Triage sees both sides. Only customer messages carry over to tool selection.
        history = [redact(m["content"])[:500] for m in self.history if m["role"] == "user"]
        replies = self.replies() if allowed.keys() & {"answer", "ask"} else Replies()
        payload = {
            "customer_history": history,
            "facts": self.facts,
            "triage": steps.task.model_dump(exclude={"phone"}),
            "request": self.intent,
            "observations": list(self.observations),
            "missing": self.needs(),
            "snippets": replies.snippets,
            "required": replies.required,
            "message": steps.message,
            "allowed": allowed,
        }
        if previous:
            payload["rejected_draft"] = redact(previous.message)
        if steps.task.intent == "support":
            payload["support_options"] = [
                "hỏi rõ biểu hiện và cùng khách kiểm tra lỗi",
                "mở phiếu để kỹ thuật viên hỗ trợ",
                "xin đổi hàng sau khi kiểm tra điều kiện và được duyệt",
            ]
        for _ in range(1 if previous else 3):
            try:
                data = run.model_call(
                    "decide",
                    {
                        **payload,
                        "remaining_calls": MAX_MODEL - run.model_calls,
                        "correction": correction,
                    },
                )
                decision = DECISION.validate_python(data)
                if decision.action not in allowed:
                    raise ValueError
                if isinstance(decision, (ReadOrder, ReadStock, Propose)) and any(
                    value != allowed[decision.action][key]
                    for key, value in decision.model_dump(exclude_none=True).items()
                ):
                    raise ValueError
                if isinstance(decision, Search) and redact(decision.query) != decision.query:
                    raise ValueError
            except ValueError:
                run.event("decision_rejected", audit=True)
                correction = "Chọn một hành động trong allowed, đúng định dạng và đúng quyền."
                continue
            run.event("decision", action=decision.action)
            return decision
        if previous:
            raise StopTurn("HUMAN_PENDING", "Cần nhân viên xác minh câu trả lời.")
        raise StopTurn("LIMITED", "Model không chọn được bước hợp lệ sau 3 lần.")

    def read(self, decision: Read):
        steps = self.steps
        if isinstance(decision, Search):
            # The sample lexical retriever sees only the body of each policy, not its title.
            hints = [q for q in self.needs() if q in {REFUND_QUERY, RETURNS_QUERY}]
            query = " ".join(dict.fromkeys([decision.query, *hints]))
            self.searches += 1
            passages = steps.search(query)
            sku = steps.order.sku if steps.order else steps.task.sku
            if self.needs_guide:
                passages = [p for p in passages if p.chunk_id.startswith("faq#") and p.sku == sku]
            self.sources.update({p.chunk_id: p for p in passages})
            self.observations.append(
                {"tool": decision.action, "query": query, "found": [p.chunk_id for p in passages]}
            )
            if steps.support and sku and steps.task.intent == "support":
                faq = [p for p in passages if p.chunk_id.startswith("faq#") and p.sku == sku]
                if faq:
                    self.support = steps.support(
                        steps.run.session,
                        steps.task.model_copy(update={"sku": sku}),
                        steps.tried,
                        faq,
                    )
            return
        if decision.action == "get_order_status":
            order = steps.read_order()
            data = order.model_dump(
                mode="json",
                include={"order_id", "status", "sku", "delivered_at", "defect_confirmed"},
            )
        else:
            data = steps.read_stock().model_dump()
        self.observations.append({"tool": decision.action, "data": data})
