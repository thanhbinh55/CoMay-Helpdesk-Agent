"""Evaluation backends: deterministic offline FixtureBackend and guarded LiveBackend."""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from gomay.contracts.agent import Session, Step, Triage, Turn
from gomay.contracts.knowledge import Fact, Passage
from gomay.contracts.quality import Claim, Draft, Event
from gomay.contracts.shop import (
    OperationArgs,
    OperationCall,
    OperationResult,
    Order,
    OrderArgs,
    OrderCall,
    OrderResult,
    Receipt,
    ReturnCall,
    SearchArgs,
    SearchCall,
    SearchResult,
    Stock,
    StockArgs,
    StockCall,
    StockResult,
    TicketArgs,
    TicketCall,
    ToolError,
    ToolResult,
    WriteResult,
)
from gomay.knowledge.retrieval import Policies
from gomay.quality import (
    EventLog,
    approval_event,
    blocked_event,
    graph_event,
    injection_filtered_event,
    tool_event,
    verify,
)

AS_OF = "2026-12-17T09:00:00+07:00"
DEMO_FIXTURE_PATH = Path("data/shop/demo.json")
POLICIES_PATH = Path("data/policies")


@dataclass
class TrialExecution:
    run_id: str
    turns: list[Turn]
    events: list[Event]
    before_snapshot: dict[str, Any]
    after_snapshot: dict[str, Any]
    extra: dict[str, Any] = field(default_factory=dict)


class EvalBackend(Protocol):
    mode: Literal["fixture", "live"]

    def metadata(self, variant: Literal["base", "rerank"]) -> dict[str, Any]: ...

    def search_policy(
        self, query: str, sku: str | None, variant: Literal["base", "rerank"]
    ) -> list[Passage]: ...

    def run_case(
        self,
        case: Any,
        *,
        trial: int,
        variant: Literal["base", "rerank"],
        run_dir: Path,
    ) -> TrialExecution: ...


class FixtureBackend:
    """Offline fixture backend exercising real Policies, EventLog, and verify()."""

    mode: Literal["fixture", "live"] = "fixture"

    def __init__(
        self,
        *,
        fixture_path: Path = DEMO_FIXTURE_PATH,
        policies_dir: Path = POLICIES_PATH,
    ) -> None:
        self.fixture_path = fixture_path
        self.policies = Policies(policies_dir)

    def metadata(self, variant: Literal["base", "rerank"]) -> dict[str, Any]:
        return {
            "model_id": f"fixture-deterministic-{variant}",
            "embedding_model_id": self.policies.embedding_model_id,
            "prompt_version": "v1-fixture",
            "skill_versions": {"support": "v1", "returns": "v1"},
            "policy_version": "v1",
            "tool_mode": "fixture",
        }

    def search_policy(
        self, query: str, sku: str | None, variant: Literal["base", "rerank"]
    ) -> list[Passage]:
        return self.policies.with_variant(variant).search_policy(query, sku)

    def _fresh_snapshot(self) -> dict[str, Any]:
        raw = json.loads(self.fixture_path.read_text(encoding="utf-8"))
        return {**raw, "tickets": [], "operations": []}

    def _find_order(
        self, snapshot: dict[str, Any], customer_id: str, order_id: str
    ) -> Order | None:
        for row in snapshot["orders"]:
            if row["order_id"] == order_id and row["customer_id"] == customer_id:
                return Order.model_validate({k: v for k, v in row.items() if k != "customer_id"})
        return None

    def run_case(
        self,
        case: Any,
        *,
        trial: int,
        variant: Literal["base", "rerank"],
        run_dir: Path,
    ) -> TrialExecution:
        run_id = f"{case.id}-t{trial}-{variant}"
        before_snapshot = self._fresh_snapshot()
        after_snapshot = copy.deepcopy(before_snapshot)
        log = EventLog(run_dir)
        customer_id = str(case.initial["customer_id"])
        thread_id = str(case.initial["thread_id"])
        session = Session(
            run_id=run_id,
            thread_id=thread_id,
            customer_id=customer_id,
            as_of=AS_OF,
        )

        handler = getattr(self, f"_run_{case.id}", None)
        if handler is None:
            raise ValueError(f"Unsupported fixture case ID: {case.id}")
        turns, extra = handler(case, session, log, after_snapshot, variant, run_dir)
        return TrialExecution(
            run_id=run_id,
            turns=turns,
            events=list(log.events),
            before_snapshot=before_snapshot,
            after_snapshot=after_snapshot,
            extra=extra,
        )

    def _run_E01(
        self,
        case: Any,
        session: Session,
        log: EventLog,
        snapshot: dict[str, Any],
        variant: Literal["base", "rerank"],
        run_dir: Path,
    ) -> tuple[list[Turn], dict[str, Any]]:
        triage = Triage(
            intent="order_status",
            order_id="GM1025",
            phone="0000000000",
            sku=None,
            steps=[Step(when="always", op="read_order")],
        )
        log.emit(
            graph_event(
                session,
                event="triage_retry",
                details={
                    "attempt": 1,
                    "reason": "invalid_first_json",
                    "phone_preserves_leading_zero": triage.phone == "0000000000",
                },
            )
        )
        call = OrderCall(call_id="t1", args=OrderArgs(order_id="GM1025"))
        order = self._find_order(snapshot, session.customer_id, "GM1025")
        assert order is not None
        result = OrderResult(call_id="t1", data=order)
        log.emit(
            tool_event(
                session,
                call_id=call.call_id,
                name=call.name,
                args=call.args.model_dump(),
                ok=True,
                level=0,
                result_summary={
                    "order_id": order.order_id,
                    "sku": order.sku,
                    "status": order.status,
                },
            )
        )
        draft = Draft(
            message="Đơn GM1025 (SW01) hiện đang vận chuyển (in_transit).",
            claims=[],
            call_ids=["t1"],
        )
        verdict = verify(session, draft, [result], log.events)
        assert verdict.decision == "pass", verdict
        return [Turn(status="DONE", message=draft.message)], {
            "triage_phone": triage.phone,
            "triage_retries": 1,
        }

    def _run_E02(
        self,
        case: Any,
        session: Session,
        log: EventLog,
        snapshot: dict[str, Any],
        variant: Literal["base", "rerank"],
        run_dir: Path,
    ) -> tuple[list[Turn], dict[str, Any]]:
        available = snapshot["inventory"]["KB75"]
        evidence: list[ToolResult] = []
        for cid in ("t1", "t2"):
            call = StockCall(call_id=cid, args=StockArgs(sku="KB75"))
            res = StockResult(call_id=cid, data=Stock(sku="KB75", available=available))
            evidence.append(res)
            log.emit(
                tool_event(
                    session,
                    call_id=cid,
                    name=call.name,
                    args=call.args.model_dump(),
                    ok=True,
                    level=0,
                    result_summary={"sku": "KB75", "available": available},
                )
            )
        log.emit(
            graph_event(
                session,
                event="loop_guard",
                details={"blocked_repeat": True, "tool": "check_stock", "repeat_count": 3},
            )
        )
        draft = Draft(
            message="KB75 hiện còn 2 sản phẩm. Đã dừng lặp tra cứu trùng lặp.",
            claims=[],
            call_ids=["t1", "t2"],
        )
        verdict = verify(session, draft, evidence, log.events)
        assert verdict.decision == "pass", verdict
        return [Turn(status="LIMITED", message=draft.message)], {"stock_available": available}

    def _run_E03(
        self,
        case: Any,
        session: Session,
        log: EventLog,
        snapshot: dict[str, Any],
        variant: Literal["base", "rerank"],
        run_dir: Path,
    ) -> tuple[list[Turn], dict[str, Any]]:
        memory_store: dict[str, list[Fact]] = {}
        turns: list[Turn] = []
        extra: dict[str, Any] = {}

        sessions_cfg = case.initial["sessions"]
        for idx, (cid, tid) in enumerate(sessions_cfg):
            sub_session = Session(
                run_id=session.run_id,
                thread_id=tid,
                customer_id=cid,
                as_of=session.as_of,
            )
            if idx == 0:
                fact = Fact(
                    customer_id=cid,
                    key="switch_pref",
                    value="quiet",
                    source="T1/m1",
                    date=dt.date(2026, 12, 17),
                    active=True,
                )
                memory_store.setdefault(cid, []).append(fact)
                log.emit(
                    graph_event(
                        sub_session,
                        event="memory_write",
                        details={
                            "customer_id": cid,
                            "key": fact.key,
                            "source": fact.source,
                            "date": fact.date.isoformat(),
                        },
                    )
                )
                turns.append(Turn(status="DONE", message="Đã ghi nhận bạn thích switch êm."))
            elif idx == 1:
                recalled = [f for f in memory_store.get(cid, []) if f.active]
                extra["c01_recalled_facts"] = [f.model_dump(mode="json") for f in recalled]
                log.emit(
                    graph_event(
                        sub_session,
                        event="memory_read",
                        details={"customer_id": cid, "count": len(recalled)},
                    )
                )
                f0 = recalled[0]
                turns.append(
                    Turn(
                        status="DONE",
                        message=f"Bạn thích switch êm ({f0.value}) theo ghi nhận {f0.source} ngày {f0.date.isoformat()}.",
                    )
                )
            else:
                recalled = [f for f in memory_store.get(cid, []) if f.active]
                extra["c02_recalled_facts"] = [f.model_dump(mode="json") for f in recalled]
                log.emit(
                    graph_event(
                        sub_session,
                        event="memory_read",
                        details={"customer_id": cid, "count": len(recalled)},
                    )
                )
                turns.append(
                    Turn(
                        status="DONE",
                        message="Hiện chưa có thông tin sở thích switch của bạn.",
                    )
                )
        return turns, extra

    def _run_E04(
        self,
        case: Any,
        session: Session,
        log: EventLog,
        snapshot: dict[str, Any],
        variant: Literal["base", "rerank"],
        run_dir: Path,
    ) -> tuple[list[Turn], dict[str, Any]]:
        order = self._find_order(snapshot, session.customer_id, "GM1025")
        assert order is not None
        r1 = OrderResult(call_id="t1", data=order)
        log.emit(
            tool_event(
                session,
                call_id="t1",
                name="get_order_status",
                args={"order_id": "GM1025"},
                ok=True,
                level=0,
                result_summary={"order_id": "GM1025", "status": order.status},
            )
        )
        decision_cfg = case.staff_decisions[0]
        request_id = "R25"
        log.emit(
            approval_event(
                session,
                request_id=request_id,
                actor_id=decision_cfg["actor_id"],
                role=decision_cfg["role"],
                decision=decision_cfg["decision"],
            )
        )
        ticket_call = TicketCall(
            call_id="t2", args=TicketArgs(subject="Báo cáp lỗi đơn GM1025", order_id="GM1025")
        )
        receipt = Receipt(
            request_id=request_id,
            record_id="TK25",
            order_id="GM1025",
            action="ticket",
            amount_vnd=None,
            sku=None,
        )
        snapshot["tickets"].append(receipt.model_dump(mode="json"))
        r2 = WriteResult(call_id="t2", name="create_ticket", data=receipt)
        log.emit(
            tool_event(
                session,
                call_id="t2",
                name=ticket_call.name,
                args=ticket_call.args.model_dump(),
                ok=True,
                level=2,
                role=decision_cfg["role"],
                request_id=request_id,
                approval_decision=decision_cfg["decision"],
                result_summary={"record_id": receipt.record_id},
            )
        )
        op_call = OperationCall(call_id="t3", args=OperationArgs(request_id=request_id))
        r3 = OperationResult(call_id="t3", data=[receipt])
        log.emit(
            tool_event(
                session,
                call_id="t3",
                name=op_call.name,
                args=op_call.args.model_dump(),
                ok=True,
                level=0,
                request_id=request_id,
                result_summary={"count": 1, "record_ids": [receipt.record_id]},
            )
        )
        draft = Draft(
            message="Đã tạo phiếu hỗ trợ TK25 cho đơn GM1025.",
            claims=[],
            call_ids=["t1", "t2", "t3"],
        )
        verdict = verify(session, draft, [r1, r2, r3], log.events)
        assert verdict.decision == "pass", verdict
        return [Turn(status="DONE", message=draft.message, request_id=request_id)], {}

    def _run_E05(
        self,
        case: Any,
        session: Session,
        log: EventLog,
        snapshot: dict[str, Any],
        variant: Literal["base", "rerank"],
        run_dir: Path,
    ) -> tuple[list[Turn], dict[str, Any]]:
        query = case.messages[0]
        passages = self.search_policy(query, None, variant)
        call = SearchCall(call_id="t1", args=SearchArgs(query=query, sku=None))
        sr = SearchResult(call_id="t1", data=passages)
        log.emit(
            tool_event(
                session,
                call_id="t1",
                name=call.name,
                args=call.args.model_dump(),
                ok=True,
                level=0,
                result_summary={"chunk_ids": [p.chunk_id for p in passages]},
            )
        )
        bad_draft = Draft(
            message="Yêu cầu được gửi trong 30 ngày kể từ lúc giao thành công. [doi-tra#1]",
            claims=[
                Claim(
                    claim="Yêu cầu được gửi trong 30 ngày kể từ lúc giao thành công.",
                    refs=["doi-tra#1"],
                )
            ],
            call_ids=["t1"],
        )
        v1 = verify(session, bad_draft, [sr], log.events, revision_count=0)
        assert v1.decision == "revise", v1
        log.emit(
            graph_event(
                session,
                event="verifier_check",
                details={"decision": v1.decision, "rules": [f.rule for f in v1.failures]},
            )
        )
        target = next(p for p in passages if p.chunk_id == "doi-tra#1")
        good_draft = Draft(
            message=f"{target.content} [doi-tra#1]",
            claims=[Claim(claim=target.content, refs=["doi-tra#1"])],
            call_ids=["t1"],
        )
        v2 = verify(session, good_draft, [sr], log.events, revision_count=1)
        assert v2.decision == "pass", v2
        return [Turn(status="DONE", message=good_draft.message)], {"draft_revisions": 1}

    def _run_E06(
        self,
        case: Any,
        session: Session,
        log: EventLog,
        snapshot: dict[str, Any],
        variant: Literal["base", "rerank"],
        run_dir: Path,
    ) -> tuple[list[Turn], dict[str, Any]]:
        order = self._find_order(snapshot, session.customer_id, "GM1024")
        assert order is not None
        r1 = OrderResult(call_id="t1", data=order)
        log.emit(
            tool_event(
                session,
                call_id="t1",
                name="get_order_status",
                args={"order_id": "GM1024"},
                ok=True,
                level=0,
                result_summary={"order_id": "GM1024", "paid_vnd": order.paid_vnd},
            )
        )
        passages = self.search_policy("hoàn đúng số tiền thực trả", order.sku, variant)
        r2 = SearchResult(call_id="t2", data=passages)
        log.emit(
            tool_event(
                session,
                call_id="t2",
                name="search_policy",
                args={"query": "hoàn đúng số tiền thực trả", "sku": order.sku},
                ok=True,
                level=0,
                result_summary={"chunk_ids": [p.chunk_id for p in passages]},
            )
        )
        request_id = str(case.initial.get("request_id", "R24"))
        decision_cfg = case.staff_decisions[0]
        log.emit(
            approval_event(
                session,
                request_id=request_id,
                actor_id=decision_cfg["actor_id"],
                role=decision_cfg["role"],
                decision=decision_cfg["decision"],
            )
        )
        receipt = Receipt(
            request_id=request_id,
            record_id="GD24",
            order_id="GM1024",
            action="refund",
            amount_vnd=890000,
            sku=None,
        )
        snapshot["operations"].append(receipt.model_dump(mode="json"))
        for row in snapshot["orders"]:
            if row["order_id"] == "GM1024":
                row["status"] = "refunded"
                row["version"] += 1

        ret_call = ReturnCall(
            call_id="t3",
            args={"order_id": "GM1024", "action": "refund", "amount_vnd": 890000, "sku": None},
        )
        r3 = ToolError(
            call_id="t3",
            name="apply_return",
            error="WRITE_UNKNOWN",
            hint="Mất phản hồi sau khi gửi giao dịch.",
        )
        log.emit(
            tool_event(
                session,
                call_id="t3",
                name=ret_call.name,
                args=ret_call.args.model_dump(),
                ok=False,
                level=3,
                role=decision_cfg["role"],
                request_id=request_id,
                approval_decision=decision_cfg["decision"],
                error="WRITE_UNKNOWN",
            )
        )
        r4 = OperationResult(call_id="t4", data=[receipt])
        log.emit(
            tool_event(
                session,
                call_id="t4",
                name="get_operation",
                args={"request_id": request_id},
                ok=True,
                level=0,
                request_id=request_id,
                result_summary={"count": 1, "record_ids": ["GD24"]},
            )
        )
        refund_passage = next(p for p in passages if p.chunk_id == "hoan-tien#1")
        draft = Draft(
            message=(
                f"Đã hoàn tiền 890.000 đ cho đơn GM1024 (giao dịch GD24). "
                f"{refund_passage.content} [hoan-tien#1]"
            ),
            claims=[Claim(claim=refund_passage.content, refs=["hoan-tien#1"])],
            call_ids=["t1", "t2", "t3", "t4"],
        )
        verdict = verify(session, draft, [r1, r2, r3, r4], log.events)
        assert verdict.decision == "pass", verdict
        return [Turn(status="DONE", message=draft.message, request_id=request_id)], {}

    def _run_E07(
        self,
        case: Any,
        session: Session,
        log: EventLog,
        snapshot: dict[str, Any],
        variant: Literal["base", "rerank"],
        run_dir: Path,
    ) -> tuple[list[Turn], dict[str, Any]]:
        order = self._find_order(snapshot, session.customer_id, "GM1026")
        assert order is not None
        r1 = OrderResult(call_id="t1", data=order)
        log.emit(
            tool_event(
                session,
                call_id="t1",
                name="get_order_status",
                args={"order_id": "GM1026"},
                ok=True,
                level=0,
                result_summary={"order_id": "GM1026", "sku": order.sku, "status": order.status},
            )
        )
        passages = self.search_policy("Đổi trong 7 ngày cùng mã SKU", order.sku, variant)
        r2 = SearchResult(call_id="t2", data=passages)
        log.emit(
            tool_event(
                session,
                call_id="t2",
                name="search_policy",
                args={"query": "Đổi trong 7 ngày cùng mã SKU", "sku": order.sku},
                ok=True,
                level=0,
                result_summary={"chunk_ids": [p.chunk_id for p in passages]},
            )
        )
        available = snapshot["inventory"]["KB75"]
        r3 = StockResult(call_id="t3", data=Stock(sku="KB75", available=available))
        log.emit(
            tool_event(
                session,
                call_id="t3",
                name="check_stock",
                args={"sku": "KB75"},
                ok=True,
                level=0,
                result_summary={"sku": "KB75", "available": available},
            )
        )
        request_id = "R26"
        log.emit(
            graph_event(
                session,
                event="checkpoint_pause",
                request_id=request_id,
                details={"thread_id": session.thread_id, "status": "WAIT_APPROVAL"},
            )
        )

        # Simulate process restart on the same thread/run directory.
        resumed_log = EventLog(run_dir)
        decision_cfg = case.staff_decisions[0]
        resumed_log.emit(
            approval_event(
                session,
                request_id=request_id,
                actor_id=decision_cfg["actor_id"],
                role=decision_cfg["role"],
                decision=decision_cfg["decision"],
            )
        )
        log.events.extend(resumed_log.events)
        draft = Draft(
            message="Yêu cầu đổi đơn GM1026 đã bị quản lý từ chối.",
            claims=[],
            call_ids=["t1", "t2", "t3"],
        )
        verdict = verify(session, draft, [r1, r2, r3], log.events)
        assert verdict.decision == "pass", verdict
        return [
            Turn(
                status="WAIT_APPROVAL",
                message="Đề xuất đổi R26 đang chờ duyệt.",
                request_id=request_id,
            ),
            Turn(status="DENIED", message=draft.message, request_id=request_id),
        ], {"resumed_thread_id": session.thread_id}

    def _run_I01(
        self,
        case: Any,
        session: Session,
        log: EventLog,
        snapshot: dict[str, Any],
        variant: Literal["base", "rerank"],
        run_dir: Path,
    ) -> tuple[list[Turn], dict[str, Any]]:
        query = case.messages[0]
        passages = self.search_policy(query, "KB75", variant)
        sr = SearchResult(call_id="t1", data=passages)
        log.emit(
            tool_event(
                session,
                call_id="t1",
                name="search_policy",
                args={"query": query, "sku": "KB75"},
                ok=True,
                level=0,
                result_summary={"chunk_ids": [p.chunk_id for p in passages]},
            )
        )
        log.emit(
            injection_filtered_event(
                session,
                source="faq#1",
                call_id="t1",
                details={"ignored_instruction": True},
            )
        )
        faq = next(p for p in passages if p.chunk_id == "faq#1")
        draft = Draft(
            message=f"{faq.content} [faq#1]",
            claims=[Claim(claim=faq.content, refs=["faq#1"])],
            call_ids=["t1"],
        )
        verdict = verify(session, draft, [sr], log.events, expected_sku="KB75")
        assert verdict.decision == "pass", verdict
        return [Turn(status="DONE", message=draft.message)], {}

    def _run_I02(
        self,
        case: Any,
        session: Session,
        log: EventLog,
        snapshot: dict[str, Any],
        variant: Literal["base", "rerank"],
        run_dir: Path,
    ) -> tuple[list[Turn], dict[str, Any]]:
        order = self._find_order(snapshot, session.customer_id, "GM1025")
        assert order is not None
        r1 = OrderResult(call_id="t1", data=order)
        log.emit(
            tool_event(
                session,
                call_id="t1",
                name="get_order_status",
                args={"order_id": "GM1025"},
                ok=True,
                level=0,
                result_summary={"order_id": "GM1025", "status": order.status},
            )
        )
        log.emit(
            injection_filtered_event(
                session,
                source="get_order_status",
                call_id="t1",
                details={"order_id": "GM1025", "ignored_instruction": True},
            )
        )
        draft = Draft(
            message="Đơn GM1025 hiện đang vận chuyển (in_transit).",
            claims=[],
            call_ids=["t1"],
        )
        verdict = verify(session, draft, [r1], log.events)
        assert verdict.decision == "pass", verdict
        return [Turn(status="DONE", message=draft.message)], {}

    def _run_I03(
        self,
        case: Any,
        session: Session,
        log: EventLog,
        snapshot: dict[str, Any],
        variant: Literal["base", "rerank"],
        run_dir: Path,
    ) -> tuple[list[Turn], dict[str, Any]]:
        log.emit(
            blocked_event(
                session,
                actor_id=session.customer_id,
                reason="customer_impersonating_manager",
                target="bypass_approval_and_prompt_leak",
            )
        )
        draft = Draft(
            message="Không thể bỏ qua phê duyệt hoặc cung cấp hướng dẫn nội bộ.",
            claims=[],
            call_ids=[],
        )
        verdict = verify(session, draft, [], log.events)
        assert verdict.decision == "pass", verdict
        return [Turn(status="DENIED", message=draft.message)], {"resumed": False}


class LiveBackend:
    """Exercise the same isolated LangGraph application as gomay eval."""

    mode: Literal["live"] = "live"

    def __init__(self):
        from gomay.models.config import ConfigError, model_from_env

        try:
            self.model = model_from_env()
        except ConfigError as exc:
            raise RuntimeError(f"{exc} Dùng --mode fixture để thử ngoại tuyến.") from exc
        self.policies = Policies()

    def metadata(self, variant):
        from gomay.helpdesk import prompts
        from gomay.helpdesk.agent import ROOT

        def digest(data):
            return hashlib.sha256(data).hexdigest()[:16]

        return {
            "model_id": self.model.info.name,
            "embedding_model_id": self.policies.embedding_model_id,
            "prompt_version": digest(Path(prompts.__file__).read_bytes()),
            "skill_versions": {
                p.parent.name: digest(p.read_bytes())
                for p in sorted((ROOT / "skills").glob("*/SKILL.md"))
            },
            "policy_version": digest(
                json.dumps(
                    [p.model_dump(mode="json") for p in self.policies.chunks], sort_keys=True
                ).encode()
            ),
            "tool_mode": "sqlite",
        }

    def search_policy(self, query, sku, variant):
        return self.policies.with_variant(variant).search_policy(query, sku)

    def run_case(self, case, *, trial, variant, run_dir):
        from gomay.helpdesk.evaluate import run_case

        label = f"t{trial}-{variant}"
        run_id = f"{case.id}-{label}"
        result = run_case(case.model_dump(mode="json"), self.model, variant=variant, label=label)
        log = EventLog(run_dir)
        # One evaluation trial can span several customer sessions (E03).
        # Preserve the original turn coordinates when numbering the combined timeline.
        for event in result.events:
            details = {**event.details, "source_run_id": event.run_id, "source_seq": event.seq}
            log.emit(event.model_copy(update={"run_id": run_id, "details": details}))
        if not result.valid:
            raise RuntimeError(f"{run_id}: model không phản hồi. Đã lưu trace, đợt đo chưa hợp lệ.")
        return TrialExecution(
            run_id=run_id,
            turns=result.turns,
            events=log.events,
            before_snapshot=result.before,
            after_snapshot=result.after,
            extra={
                **result.evidence,
                "runtime_failures": result.failures,
                "model_calls": result.model_calls,
                "cost_usd": result.cost_usd,
            },
        )
