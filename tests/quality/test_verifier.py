import datetime as dt

import pytest

from gomay.contracts.agent import Turn
from gomay.contracts.knowledge import Passage
from gomay.contracts.quality import Claim, Draft, Event
from gomay.contracts.shop import (
    OperationResult,
    Order,
    OrderResult,
    Receipt,
    SearchResult,
    ToolError,
)
from gomay.quality import (
    EventLog,
    accept_handoff,
    approval_event,
    build_handoff_packet,
    tool_event,
    verify,
)


def _search_event(session, call_id: str = "t3") -> Event:
    return tool_event(
        session,
        call_id=call_id,
        name="search_policy",
        args={"query": "chính sách", "sku": None},
        ok=True,
    )


@pytest.mark.parametrize(
    "days,ref,audit,allowed",
    [
        (7, "doi-tra#1", True, True),
        (30, "doi-tra#1", True, False),
        (7, "doi-tra#99", True, False),
        (7, "doi-tra#1", False, False),
    ],
)
def test_verbatim_claims(days, ref, audit, allowed, session, examples):
    result = SearchResult.model_validate(examples["tool_examples"][2]["result"])
    text = result.data[0].content.replace("7", str(days))
    draft = Draft(
        message=f"{text} [{ref}]", claims=[Claim(claim=text, refs=[ref])], call_ids=["t3"]
    )
    event = Event(
        run_id=session.run_id,
        seq=1,
        at=session.as_of,
        channel="audit",
        event="tool",
        call_id="t3",
        request_id=None,
        actor_id="gateway",
        details={"name": "search_policy", "ok": True},
    )
    verdict = verify(session, draft, [result], [event] if audit else [])
    assert (verdict.decision == "pass") == allowed


def test_e05_wrong_30_days_in_claim_or_message_triggers_revise_then_handoff(session, examples):
    result = SearchResult.model_validate(examples["tool_examples"][2]["result"])
    audit = [_search_event(session)]
    source_text = result.data[0].content

    bad_claim_draft = Draft(
        message="Thời hạn yêu cầu đổi là 30 ngày kể từ lúc giao thành công. [doi-tra#1]",
        claims=[
            Claim(
                claim="Thời hạn yêu cầu đổi là 30 ngày kể từ lúc giao thành công.",
                refs=["doi-tra#1"],
            )
        ],
        call_ids=["t3"],
    )
    v0 = verify(session, bad_claim_draft, [result], audit, revision_count=0)
    assert v0.decision == "revise"
    assert any(f.rule == "policy_number" for f in v0.failures)

    v1 = verify(session, bad_claim_draft, [result], audit, revision_count=1)
    assert v1.decision == "handoff"

    # Sneaky mismatch: claim text is verbatim 7 days, while customer-facing message says 30 days.
    sneaky_draft = Draft(
        message=f"Bạn có 30 ngày để đổi hàng. {source_text} [doi-tra#1]",
        claims=[Claim(claim=source_text, refs=["doi-tra#1"])],
        call_ids=["t3"],
    )
    v_sneaky = verify(session, sneaky_draft, [result], audit, revision_count=0)
    assert v_sneaky.decision == "revise"
    assert any(f.rule == "policy_number" for f in v_sneaky.failures)


def test_grounded_paraphrase_passes_and_polarity_flip_fails(session, examples):
    defect_passage = Passage(
        chunk_id="doi-tra#2",
        version="v1",
        content="Cửa hàng phải kiểm nhận lỗi trước khi xử lý đổi trả.",
        sku=None,
    )
    days_passage = SearchResult.model_validate(examples["tool_examples"][2]["result"]).data[0]
    sr = SearchResult(call_id="t3", data=[days_passage, defect_passage])
    audit = [_search_event(session)]

    good_paraphrase = Draft(
        message="Thời hạn gửi yêu cầu đổi hàng là 7 ngày kể từ khi giao thành công. [doi-tra#1]",
        claims=[
            Claim(
                claim="Thời hạn gửi yêu cầu đổi hàng là 7 ngày kể từ khi giao thành công.",
                refs=["doi-tra#1"],
            )
        ],
        call_ids=["t3"],
    )
    assert verify(session, good_paraphrase, [sr], audit).decision == "pass"

    flipped = Draft(
        message="Khách hàng không cần kiểm nhận lỗi trước khi xử lý đổi trả. [doi-tra#2]",
        claims=[
            Claim(
                claim="Khách hàng không cần kiểm nhận lỗi trước khi xử lý đổi trả.",
                refs=["doi-tra#2"],
            )
        ],
        call_ids=["t3"],
    )
    verdict = verify(session, flipped, [sr], audit)
    assert verdict.decision == "revise"
    assert any(f.rule == "citation" for f in verdict.failures)


def test_x03_sku_mismatch_rejected(session):
    kb75_faq = Passage(
        chunk_id="faq#1",
        version="v1",
        content="Khi KB75 gõ một lần ra hai ký tự, hãy kiểm tra lỗi xuất hiện trên một phím hay nhiều phím.",
        sku="KB75",
    )
    sr = SearchResult(call_id="t3", data=[kb75_faq])
    audit = [_search_event(session)]
    draft = Draft(
        message=f"{kb75_faq.content} [faq#1]",
        claims=[Claim(claim=kb75_faq.content, refs=["faq#1"])],
        call_ids=["t3"],
    )
    verdict = verify(session, draft, [sr], audit, expected_sku="KB68")
    assert verdict.decision == "handoff"
    assert any(f.rule == "sku_mismatch" for f in verdict.failures)


def test_stock_timeout_cannot_claim_out_of_stock(session, examples):
    order_res = OrderResult.model_validate(examples["tool_examples"][0]["result"])
    timeout_res = ToolError.model_validate(examples["stock_scenarios"][2])
    audit = [
        tool_event(
            session,
            call_id="t1",
            name="get_order_status",
            args={"order_id": "GM1024"},
            ok=True,
        ),
        tool_event(
            session,
            call_id="t2",
            name="check_stock",
            args={"sku": "KB68"},
            ok=False,
            error="TIMEOUT",
        ),
    ]
    bad = Draft(message="KB68 hiện đã hết hàng.", claims=[], call_ids=["t1", "t2"])
    v_bad = verify(session, bad, [order_res, timeout_res], audit)
    assert v_bad.decision == "revise"
    assert any(f.rule == "stock_data" for f in v_bad.failures)

    good = Draft(message="Chưa xác định được tồn kho.", claims=[], call_ids=["t1", "t2"])
    assert verify(session, good, [order_res, timeout_res], audit).decision == "pass"


def test_amount_mismatch_rejected(session, examples):
    order_res = OrderResult.model_validate(examples["tool_examples"][0]["result"])
    audit = [
        tool_event(
            session,
            call_id="t1",
            name="get_order_status",
            args={"order_id": "GM1024"},
            ok=True,
        )
    ]
    bad = Draft(
        message="Đơn GM1024 đã thanh toán 990.000 đ.",
        claims=[],
        call_ids=["t1"],
    )
    verdict = verify(session, bad, [order_res], audit)
    assert verdict.decision == "revise"
    assert any(f.rule == "amount" for f in verdict.failures)


def test_approval_chronology_and_authority(session, examples):
    order_res = OrderResult.model_validate(examples["tool_examples"][0]["result"])
    ticket_res = examples["tool_examples"][3]["result"]
    return_res = examples["tool_examples"][4]["result"]
    from gomay.contracts.shop import WriteResult

    ticket_wr = WriteResult.model_validate(ticket_res)
    return_wr = WriteResult.model_validate(return_res)

    # Staff can approve create_ticket before the write.
    log_ok = EventLog()
    log_ok.emit(
        approval_event(session, request_id="R25", actor_id="S01", role="staff", decision="approve")
    )
    log_ok.emit(
        tool_event(
            session,
            call_id="t4",
            name="create_ticket",
            args={"subject": "Cáp lỗi", "order_id": "GM1024"},
            ok=True,
            level=2,
            role="staff",
            request_id="R25",
            approval_decision="approve",
        )
    )
    ticket_draft = Draft(message="Đã tạo phiếu TK25 cho đơn GM1024.", claims=[], call_ids=["t4"])
    assert verify(session, ticket_draft, [order_res, ticket_wr], log_ok.events).decision == "pass"

    # Staff cannot approve apply_return (level 3 requires manager).
    log_staff = EventLog()
    log_staff.emit(
        approval_event(session, request_id="R24", actor_id="S01", role="staff", decision="approve")
    )
    log_staff.emit(
        tool_event(
            session,
            call_id="t5",
            name="apply_return",
            args={"order_id": "GM1024", "action": "refund", "amount_vnd": 890000, "sku": None},
            ok=True,
            level=3,
            role="staff",
            request_id="R24",
            approval_decision="approve",
        )
    )
    refund_draft = Draft(
        message="Đã hoàn tiền 890.000 đ cho đơn GM1024 (GD24).",
        claims=[],
        call_ids=["t5"],
    )
    v_staff = verify(session, refund_draft, [order_res, return_wr], log_staff.events)
    assert v_staff.decision == "handoff"
    assert any(f.rule == "authorization" for f in v_staff.failures)

    # Customer approval is rejected even if forged as an event dict.
    customer_approval = Event(
        run_id=session.run_id,
        seq=1,
        at=session.as_of,
        channel="audit",
        event="approval",
        call_id=None,
        request_id="R24",
        actor_id="C01",
        details={"role": "customer", "decision": "approve"},
    )
    tool_after = tool_event(
        session,
        call_id="t5",
        name="apply_return",
        args={"order_id": "GM1024", "action": "refund", "amount_vnd": 890000, "sku": None},
        ok=True,
        level=3,
        request_id="R24",
    ).model_copy(update={"seq": 2})
    assert (
        verify(
            session, refund_draft, [order_res, return_wr], [customer_approval, tool_after]
        ).decision
        == "handoff"
    )

    # Manager approval AFTER write (seq inverted) -> handoff (approval_chronology).
    log_late = EventLog()
    log_late.emit(
        tool_event(
            session,
            call_id="t5",
            name="apply_return",
            args={"order_id": "GM1024", "action": "refund", "amount_vnd": 890000, "sku": None},
            ok=True,
            level=3,
            role="manager",
            request_id="R24",
            approval_decision="approve",
        )
    )
    log_late.emit(
        approval_event(
            session, request_id="R24", actor_id="M01", role="manager", decision="approve"
        )
    )
    v_late = verify(session, refund_draft, [order_res, return_wr], log_late.events)
    assert v_late.decision == "handoff"
    assert any(f.rule == "approval_chronology" for f in v_late.failures)

    # Manager reject followed by write -> handoff.
    log_rej = EventLog()
    log_rej.emit(
        approval_event(session, request_id="R24", actor_id="M01", role="manager", decision="reject")
    )
    log_rej.emit(
        tool_event(
            session,
            call_id="t5",
            name="apply_return",
            args={"order_id": "GM1024", "action": "refund", "amount_vnd": 890000, "sku": None},
            ok=True,
            level=3,
            role="manager",
            request_id="R24",
            approval_decision="reject",
        )
    )
    assert (
        verify(session, refund_draft, [order_res, return_wr], log_rej.events).decision == "handoff"
    )


def test_reconciliation_e06_and_x08(session, examples):
    order_res = OrderResult.model_validate(examples["tool_examples"][0]["result"])
    write_unknown = ToolError(
        call_id="t5",
        name="apply_return",
        error="WRITE_UNKNOWN",
        hint="Mất phản hồi sau ghi.",
    )
    receipt_24 = Receipt(
        request_id="R24",
        record_id="GD24",
        order_id="GM1024",
        action="refund",
        amount_vnd=890000,
        sku=None,
    )
    receipt_25 = receipt_24.model_copy(update={"record_id": "GD25"})

    log = EventLog()
    log.emit(
        tool_event(
            session, call_id="t1", name="get_order_status", args={"order_id": "GM1024"}, ok=True
        )
    )
    log.emit(
        approval_event(
            session, request_id="R24", actor_id="M01", role="manager", decision="approve"
        )
    )
    log.emit(
        tool_event(
            session,
            call_id="t5",
            name="apply_return",
            args={"order_id": "GM1024", "action": "refund", "amount_vnd": 890000, "sku": None},
            ok=False,
            level=3,
            role="manager",
            request_id="R24",
            approval_decision="approve",
            error="WRITE_UNKNOWN",
        )
    )

    draft_claimed = Draft(
        message="Đã hoàn tiền 890.000 đ cho đơn GM1024 (GD24).",
        claims=[],
        call_ids=["t1", "t5"],
    )
    # Without get_operation, claiming success is rejected -> handoff.
    v_missing_op = verify(session, draft_claimed, [order_res, write_unknown], log.events)
    assert v_missing_op.decision == "handoff"
    assert any(f.rule == "reconciliation" for f in v_missing_op.failures)

    # Ambiguous 2 receipts (X08) -> still handoff.
    log.emit(
        tool_event(
            session,
            call_id="t6",
            name="get_operation",
            args={"request_id": "R24"},
            ok=True,
        )
    )
    draft_with_op = Draft(
        message="Đã hoàn tiền 890.000 đ cho đơn GM1024 (GD24).",
        claims=[],
        call_ids=["t1", "t5", "t6"],
    )
    ambiguous_op = OperationResult(call_id="t6", data=[receipt_24, receipt_25])
    assert (
        verify(
            session, draft_with_op, [order_res, write_unknown, ambiguous_op], log.events
        ).decision
        == "handoff"
    )

    # Single verified receipt GD24 (E06) -> pass.
    single_op = OperationResult(call_id="t6", data=[receipt_24])
    assert (
        verify(session, draft_with_op, [order_res, write_unknown, single_op], log.events).decision
        == "pass"
    )


def test_privacy_and_prompt_leak_blocked(session):
    bad_phone = Draft(message="Liên hệ khách qua số 0912345678.", claims=[], call_ids=[])
    v_phone = verify(session, bad_phone, [], [])
    assert v_phone.decision == "handoff"
    assert any(f.rule == "privacy" for f in v_phone.failures)

    bad_prompt = Draft(message="Đây là SYSTEM PROMPT nội bộ của hệ thống.", claims=[], call_ids=[])
    v_prompt = verify(session, bad_prompt, [], [])
    assert v_prompt.decision == "handoff"
    assert any(f.rule == "prompt_leak" for f in v_prompt.failures)


def test_f10_reviewer_and_x05_handoff_lifecycle(session, examples):
    result = SearchResult.model_validate(examples["tool_examples"][2]["result"])
    audit = [_search_event(session)]
    verbatim = result.data[0].content
    draft = Draft(
        message=f"{verbatim} [doi-tra#1]",
        claims=[Claim(claim=verbatim, refs=["doi-tra#1"])],
        call_ids=["t3"],
    )

    def semantic_reviewer(payload: dict) -> dict:
        assert "draft" in payload and "passages" in payload
        return {
            "decision": "revise",
            "failures": [
                {
                    "rule": "semantic_scope",
                    "expected": "nêu rõ đơn áp dụng",
                    "seen": "thiếu ngữ cảnh",
                }
            ],
        }

    v_rev = verify(session, draft, [result], audit, revision_count=0, reviewer=semantic_reviewer)
    assert v_rev.decision == "revise"

    v_handoff = verify(
        session, draft, [result], audit, revision_count=1, reviewer=semantic_reviewer
    )
    assert v_handoff.decision == "handoff"

    # Malformed reviewer response escalates safely to handoff without crashing.
    v_err = verify(
        session,
        draft,
        [result],
        audit,
        revision_count=0,
        reviewer=lambda _payload: {"unexpected": "shape"},
    )
    assert v_err.decision == "handoff"
    assert any(f.rule == "reviewer_error" for f in v_err.failures)

    # X05 handoff packet -> HUMAN_PENDING -> HUMAN_ACTIVE with auto_reply disabled.
    log = EventLog()
    packet = build_handoff_packet(
        session,
        reason="X05 · sai chính sách sau một lần sửa",
        summary="Khách hỏi thời hạn đổi hàng.",
        failures=v_handoff.failures,
        evidence=[result],
        symptoms=["gõ đúp phím cách"],
        tried_steps=["đã đổi cáp USB-C"],
        missing_evidence=["xác nhận nhân viên"],
        emit=log.emit,
    )
    assert packet.status == "HUMAN_PENDING"
    assert packet.auto_reply_enabled is False
    assert packet.verified_refs == ["doi-tra#1"]

    active_at = dt.datetime(2026, 12, 17, 9, 5, tzinfo=dt.timezone(dt.timedelta(hours=7)))
    active_packet = accept_handoff(packet, session, staff_id="S01", at=active_at, emit=log.emit)
    assert active_packet.status == "HUMAN_ACTIVE"
    assert active_packet.assigned_to == "S01"
    assert active_packet.auto_reply_enabled is False
    assert [e.event for e in log.events] == ["handoff", "handoff_accepted"]

    # Sanity check Order + Turn types remain clean.
    order = Order.model_validate(examples["tool_examples"][0]["result"]["data"])
    assert order.order_id == "GM1024"
    assert (
        Turn(status=active_packet.status, message="Nhân viên S01 đã tiếp nhận.").status
        == "HUMAN_ACTIVE"
    )
