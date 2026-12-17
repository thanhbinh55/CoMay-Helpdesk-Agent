import pytest

from gomay.models.base import ModelError
from gomay.models.scripted import call, say

from .scripts import (
    CONDITIONAL,
    EXCHANGE,
    REFUND,
    app_at,
    approval,
    conditional,
    exchange,
    lookup,
    plan,
    refund,
    results,
    returns,
    search,
    stock,
    ticket,
)

STOP = say("Mình chưa thực hiện thay đổi nào.")


@pytest.mark.parametrize(
    "fault,check,write",
    [
        ("empty", True, exchange("GM1024", "KB68")),
        ("timeout", True, exchange("GM1024", "KB68")),
        (None, False, exchange("GM1024", "KB68")),
        ("empty", True, refund()),
        ("timeout", True, refund()),
    ],
)
def test_X02_condition_must_be_proven_and_explain_is_not_refund(
    tmp_path, session, fault, check, write
):
    reads = [lookup("GM1024"), search()]
    if check:
        reads.append(stock("KB68"))
    app = app_at(tmp_path, conditional(), call(*reads), call(write), STOP)
    app.shop.reset_fixture("X02", fault)
    turn = app.agent.run_turn(session, CONDITIONAL)
    assert turn.status == "DONE" and not app.agent.pending()
    assert not app.shop.snapshot()["operations"]
    assert results(app, session)[-1]["error"] == (
        "not_requested" if write == refund() else "condition_unproven"
    )


@pytest.mark.parametrize("message", ["Thôi", "Hủy yêu cầu đi", "Thôi, chỉ hỏi chính sách"])
def test_X02_customer_withdraws_before_approval(tmp_path, session, message):
    app = app_at(
        tmp_path,
        conditional(),
        call(lookup("GM1024"), stock("KB68"), search()),
        call(exchange("GM1024", "KB68")),
        plan(),
        STOP,
    )
    assert app.agent.run_turn(session, CONDITIONAL).status == "WAIT_APPROVAL"
    app.agent.run_turn(session, message)
    assert not app.agent.pending()
    with pytest.raises(ValueError):
        app.agent.resume(session, approval(session))
    assert not app.shop.snapshot()["operations"]


def test_cancellation_survives_a_broken_model(tmp_path, session):
    app = app_at(tmp_path, *returns(), ModelError("timeout", "offline"))
    app.agent.run_turn(session, REFUND)
    app.agent.run_turn(session, "Thôi")
    assert not app.agent.pending()
    with pytest.raises(ValueError):
        app.agent.resume(session, approval(session))


def test_new_write_replaces_waiting_but_unrelated_question_preserves_it(tmp_path, session):
    app = app_at(
        tmp_path,
        *returns(),
        plan("stock", "read_stock", sku="KB75"),
        call(stock("KB75")),
        say("KB75 còn 2 chiếc."),
        *returns("exchange"),
    )
    first = app.agent.run_turn(session, REFUND)
    app.agent.run_turn(session, "KB75 còn hàng không?")
    assert [p.request_id for p in app.agent.pending()] == [first.request_id]
    new = app.agent.run_turn(session, EXCHANGE)
    assert new.status == "WAIT_APPROVAL" and new.request_id != first.request_id
    assert [p.request_id for p in app.agent.pending()] == [new.request_id]
    with pytest.raises(ValueError):
        app.agent.resume(session, approval(session))


@pytest.mark.parametrize(
    "asked,triage,reads,write",
    [
        (
            "Tra đơn GM1024",
            plan("order_status", "read_order", "GM1024"),
            [lookup("GM1024")],
            ticket("GM1024"),
        ),
        (
            "Tra đơn GM1024",
            plan("return_request", "refund", "GM1024"),
            [lookup("GM1024"), search()],
            refund(),
        ),
        (
            "Đơn GM1024 có được hoàn tiền không?",
            plan("return_request", "refund", "GM1024"),
            [lookup("GM1024"), search()],
            refund(),
        ),
        (
            REFUND,
            plan("return_request", "refund", "GM1024"),
            [lookup("GM1026"), search()],
            refund("GM1026", 990000),
        ),
        (
            REFUND,
            plan("return_request", "refund", "GM1024"),
            [lookup("GM1026"), search()],
            refund(),
        ),
        (
            REFUND,
            plan("return_request", "refund", "GM1024"),
            [lookup("GM1024"), search()],
            refund(amount=1),
        ),
        (
            EXCHANGE,
            plan("return_request", "exchange", "GM1026", "KB75"),
            [lookup("GM1026"), search(), stock("KB68")],
            exchange(),
        ),
        (
            "Tạo phiếu cho đơn GM1024",
            plan("ticket", "ticket", "GM1024"),
            [lookup("GM1024")],
            ticket("GM1026"),
        ),
        (
            "Tạo phiếu cho đơn GM1024",
            plan("ticket", "ticket", "GM1024"),
            [lookup("GM1024")],
            ticket(None),
        ),
    ],
)
def test_model_cannot_invent_or_substitute_write_arguments(
    tmp_path, session, asked, triage, reads, write
):
    app = app_at(tmp_path, triage, call(*reads), call(write), STOP)
    turn = app.agent.run_turn(session, asked)
    assert turn.status == "DONE" and not app.agent.pending()
    assert results(app, session)[-1]["ok"] is False
    assert not app.shop.snapshot()["operations"]


def test_one_proposal_per_step(tmp_path, session):
    app = app_at(tmp_path, *returns()[:2], call(refund(), refund()))
    assert app.agent.run_turn(session, REFUND).status == "WAIT_APPROVAL"
    assert len(app.agent.pending()) == 1
    assert results(app, session)[-1]["error"] == "approval_pending"


def test_X07_missing_owner_and_invalid_ticket_are_actionable_errors(tmp_path, session):
    app = app_at(
        tmp_path,
        plan("ticket", "ticket", "GM1025"),
        call(lookup("GM1025")),
        call(ticket()),
        call(ticket(subject="")),
        STOP,
    )
    app.agent.run_turn(session, "Lập phiếu cho đơn GM1025.")
    failures = results(app, session)
    assert [p["error"] for p in failures] == [
        "ORDER_UNAVAILABLE",
        "order_unverified",
        "invalid_arguments",
    ]
    assert all(not p["ok"] and p["hint"] and "C02" not in repr(p) for p in failures)
    assert not app.agent.pending()


@pytest.mark.parametrize("other_thread", [False, True])
def test_X08_freeze_writes_across_customer_threads(tmp_path, session, other_thread):
    app = app_at(tmp_path, *returns(), *returns("exchange"), STOP)
    app.shop.reset_fixture("X08", "unknown_operation")
    app.agent.run_turn(session, REFUND)
    result = app.agent.resume(session, approval(session))
    assert result.status == "HUMAN_PENDING" and "GD24" not in result.message
    target = session.model_copy(update={"thread_id": "T9"}) if other_thread else session
    app.agent.run_turn(target, EXCHANGE)
    assert results(app, target)[-1]["error"] == "write_frozen"
    assert not app.agent.pending() and len(app.shop.snapshot()["operations"]) == 1


def test_freeze_blocks_already_waiting_writes_when_gateway_fails(tmp_path, session, monkeypatch):
    other = session.model_copy(update={"thread_id": "T9"})
    app = app_at(tmp_path, *returns(), *returns("exchange"))
    app.agent.run_turn(session, REFUND)
    app.agent.run_turn(other, EXCHANGE)
    dispatch = app.shop.dispatch

    def disconnect(owner, tool, *args):
        result = dispatch(owner, tool, *args)
        if tool.name == "apply_return":
            raise ConnectionError("reply lost")
        return result

    monkeypatch.setattr(app.shop, "dispatch", disconnect)
    failed = app.agent.resume(session, approval(session))
    assert failed.status == "HUMAN_PENDING" and app.agent.desk.unsettled_request("C01") == "R24"
    assert app.agent.resume(other, approval(other, "R25")).status == "HUMAN_PENDING"
    assert len(app.shop.snapshot()["operations"]) == 1
    assert app.shop.decision("R25") is None


def test_existing_case_cannot_swallow_a_later_unknown_write(tmp_path, session):
    app = app_at(tmp_path, *returns())
    app.agent.desk.open(session, "technical", "Lỗi phím", request_id=None)
    app.shop.reset_fixture("X08", "unknown_operation")
    app.agent.run_turn(session, REFUND)
    app.agent.resume(session, approval(session))
    assert app.agent.desk.unsettled_request("C01") == "R24"


@pytest.mark.parametrize(
    "message",
    [
        "Mình đổi ý, không hoàn nữa",
        "Đừng hoàn tiền đơn GM1024",
        "Hỏi chính sách hoàn tiền GM1024",
        "Đã hoàn tiền cho GM1024 chưa?",
    ],
)
def test_negative_or_explanatory_request_cannot_be_planned_as_a_write(tmp_path, session, message):
    app = app_at(tmp_path, *returns(), STOP)
    assert app.agent.run_turn(session, message).status == "DONE"
    assert not app.agent.pending()


def test_related_question_does_not_cancel_the_pending_write(tmp_path, session):
    app = app_at(tmp_path, *returns(), plan("return_request", "refund", "GM1024"), STOP)
    app.agent.run_turn(session, REFUND)
    app.agent.run_turn(session, "GM1024 có được hoàn tiền không?")
    assert [p.request_id for p in app.agent.pending()] == ["R24"]


def test_current_order_overrides_an_old_order_in_the_dialog(tmp_path, session):
    app = app_at(
        tmp_path,
        plan("order_status", "read_order", "GM1024"),
        call(lookup("GM1024")),
        say("Đơn GM1024 đã giao."),
        *returns(),
        STOP,
    )
    assert app.agent.run_turn(session, "Xem GM1024.").status == "DONE"
    assert app.agent.run_turn(session, "Hoàn tiền GM1026 giúp mình").status == "DONE"
    assert not app.agent.pending()


def test_one_hint_lists_every_required_lookup(tmp_path, session):
    app = app_at(
        tmp_path, plan("return_request", "exchange", "GM1026", "KB75"), call(exchange()), STOP
    )
    app.agent.run_turn(session, EXCHANGE)
    hint = results(app, session)[-1]["hint"]
    assert all(name in hint for name in ("get_order_status", "check_stock", "search_policy"))


def test_old_policy_is_reusable_but_previous_stock_and_order_are_not(tmp_path, session):
    app = app_at(
        tmp_path,
        plan("policy", "explain_policy"),
        call(lookup("GM1026"), stock("KB75"), search()),
        STOP,
        plan("return_request", "exchange", "GM1026", "KB75"),
        call(exchange()),
        call(lookup("GM1026"), stock("KB75")),
        call(exchange()),
        STOP,
    )
    app.agent.run_turn(session, "Chính sách đổi hàng cho GM1026?")
    turn = app.agent.run_turn(session, EXCHANGE)
    hint = results(app, session)[3]["hint"]
    assert "check_stock" in hint and "get_order_status" in hint and "search_policy" not in hint
    assert turn.status == "WAIT_APPROVAL"


@pytest.mark.parametrize("changes", [{"sku": "KB75"}, {"amount_vnd": "890000"}])
def test_refund_must_match_the_contract_without_silent_coercion(tmp_path, session, changes):
    name, args = refund()
    app = app_at(tmp_path, *returns()[:2], call((name, {**args, **changes})), STOP)
    app.agent.run_turn(session, REFUND)
    assert not app.agent.pending()


def test_exchange_cannot_include_a_refund_amount(tmp_path, session):
    name, args = exchange()
    app = app_at(
        tmp_path, *returns("exchange")[:2], call((name, {**args, "amount_vnd": 100})), STOP
    )
    app.agent.run_turn(session, EXCHANGE)
    assert not app.agent.pending()


def test_revision_cannot_switch_to_writing(tmp_path, session):
    app = app_at(tmp_path, *returns()[:2], say("Đã hoàn tiền rồi."), call(refund()), STOP)
    app.agent.run_turn(session, REFUND)
    assert not app.agent.pending()


@pytest.mark.parametrize(
    "message",
    [
        "GM1024 được hoàn tiền không?",
        "Đơn GM1024 hoàn tiền rồi à?",
        "GM1024 hoàn tiền mất mấy ngày?",
        "Phí hoàn tiền GM1024 là bao nhiêu?",
        "GM1024 không muốn được hoàn nữa",
        "Nếu KB68 hết hàng thì hoàn tiền GM1024 cho mình",
        "GM1024 còn KB68 thì đổi, hết thì hoàn tiền.",
    ],
)
def test_planner_cannot_turn_questions_or_conditions_into_unconditional_refunds(
    tmp_path, session, message
):
    app = app_at(tmp_path, *returns(), STOP)
    app.agent.run_turn(session, message)
    assert not app.agent.pending()


def test_clarifying_an_explicit_request_can_supply_just_the_order_id(tmp_path, session):
    app = app_at(
        tmp_path, plan("return_request", "clarify"), say("Bạn cho xin mã đơn?"), *returns()
    )
    assert app.agent.run_turn(session, "Trả lại tiền cho mình.").status == "NEED_INPUT"
    assert app.agent.run_turn(session, "GM1024").status == "WAIT_APPROVAL"


def test_answering_an_unrelated_question_cannot_revive_a_write(tmp_path, session):
    app = app_at(
        tmp_path,
        plan("return_request", "clarify"),
        say("Bạn cho xin mã đơn?"),
        plan(),
        STOP,
        *returns(),
        STOP,
    )
    app.agent.run_turn(session, "Trả lại tiền cho mình.")
    app.agent.run_turn(session, "Thôi")
    assert app.agent.run_turn(session, "GM1024").status == "DONE"
    assert not app.agent.pending()


def test_customer_can_request_exchange_of_the_keyboard_in_use(tmp_path, session):
    app = app_at(tmp_path, *returns("exchange"))
    assert (
        app.agent.run_turn(session, "Đổi giúp mình bàn phím đang dùng trong đơn GM1026").status
        == "WAIT_APPROVAL"
    )


@pytest.mark.parametrize("fault,waiting", [("empty", True), (None, False)])
def test_customer_condition_wins_even_if_model_planned_always(tmp_path, session, fault, waiting):
    app = app_at(
        tmp_path,
        plan("return_request", "refund", "GM1024"),
        call(lookup("GM1024"), search(), stock("KB68")),
        call(refund()),
        STOP,
    )
    app.shop.reset_fixture("condition", fault)
    app.agent.run_turn(session, "Nếu KB68 hết hàng thì hoàn tiền GM1024 cho mình")
    assert bool(app.agent.pending()) is waiting


@pytest.mark.parametrize(
    "message,triage,reads,write,status",
    [
        (
            "Cái KB75 đơn GM1026 hư rồi, lấy con mới cho tui đi",
            "exchange",
            True,
            exchange(),
            "WAIT_APPROVAL",
        ),
        ("Đơn GM1026 hư rồi, lấy con mới được ko", "exchange", True, exchange(), "DONE"),
        ("GM1026", "exchange", True, exchange(), "DONE"),
        ("Xem giúp đơn GM1026", "exchange", True, exchange(), "DONE"),
        (
            "Mở giúp mình cái phiếu đơn GM1026 bị kẹt phím",
            "ticket",
            False,
            ticket("GM1026"),
            "WAIT_APPROVAL",
        ),
        ("Đừng mở phiếu cho đơn GM1026 nhé", "ticket", False, ticket("GM1026"), "DONE"),
    ],
)
def test_unlisted_wording_is_a_request_only_when_it_is_not_a_question(
    tmp_path, session, message, triage, reads, write, status
):
    lookups = [lookup("GM1026"), search(), stock("KB75")] if reads else [lookup("GM1026")]
    intent = "ticket" if triage == "ticket" else "return_request"
    script = [plan(intent, triage, "GM1026", "KB75"), call(*lookups), call(write), say("Vâng ạ.")]
    app = app_at(tmp_path, *script, say("Vâng ạ."))
    assert app.agent.run_turn(session, message).status == status
