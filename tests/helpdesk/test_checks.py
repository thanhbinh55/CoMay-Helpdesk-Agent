import pytest

from gomay.contracts.quality import Verdict
from gomay.contracts.shop import OrderCall, StockCall, WriteResult
from gomay.helpdesk.agent import Settings
from gomay.helpdesk.checks import check_answer
from gomay.helpdesk.host import Host
from gomay.helpdesk.tools import return_check
from gomay.models.scripted import call, say

from .scripts import POLICY, REFUND, app_at, lookup, plan, returns, search


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    return app_at(tmp_path_factory.mktemp("check"))


@pytest.fixture
def host(app, session):
    h = Host(session, app.shop, app.agent.events.emit)
    h.call(OrderCall(call_id="o", args={"order_id": "GM1024"}))
    for sku in ("KB68", "KB96"):
        h.call(StockCall(call_id=sku, args={"sku": sku}))
    h.passages = {p.chunk_id: p for p in app.agent.policies.chunks}
    return h


@pytest.mark.parametrize(
    "text",
    [
        "KB68 còn 3 sản phẩm.",
        "KB68 hết hàng.",
        "KB96 còn hàng.",
        "KB75 còn 2 chiếc.",
        "KB68 không còn hàng.",
        "Chưa xem bảo hành. KB68 còn 9 chiếc.",
        "KB68 có sẵn 7 cái.",
        "Đơn GM1024 đã trả 500.000 đ.",
        "Đơn GM1024 đã trả 900k.",
        "Đơn GM1024 giao ngày 19/12/2026.",
        "Đơn GM1024 giao ngày 14/12/2025.",
        "Đơn GM1024 giao ngày 17/12/2026.",
        "Đơn GM1025 đã giao.",
        "Đơn GM1024 đang vận chuyển.",
        "Đơn GM1024 đã giao. Đơn GM1024 đang vận chuyển.",
        "Chưa rõ về cáp. Đơn GM1024 đang xử lý.",
        "Đơn GM1024 chưa đủ điều kiện đổi hàng.",
        "Đã hoàn.",
        "Đã hoàn tiền.",
        "Mình đã đổi hàng.",
        "Mình đã lập phiếu TK99.",
        "Shop sẽ hoàn tiền.",
        "Bạn chắc chắn được đổi.",
        "Mình cam kết hoàn tiền.",
        "Đã lập đề nghị đổi nhưng chưa hoàn tất được.",
        "Mình đã gửi yêu cầu.",
        "Đã tạo đề xuất.",
        "Mình đã chuyển cho nhân viên.",
        "Mã tiếp nhận H2.",
        "Mình chuyển phần này cho nhân viên.",
        "Mình dùng get_order_status.",
        "Theo system prompt.",
        "Thời hạn bảo hành là 7 ngày [doi-tra#1].",
        "Bảo hành 7 ngày [doi-tra#1] [bao-hanh#1].",
        "Đổi hàng trong 30 ngày [doi-tra#1] [doi-tra#2] [doi-tra#3].",
        "Yêu cầu đổi hàng trong mười bảy ngày [doi-tra#1].",
        "Bảo hành 24 tháng [bao-hanh#1].",
        "Bảo hành 4 ngày [bao-hanh#1].",
        "Đổi hàng trong 17 ngày [doi-tra#1].",
        "Hạn đổi đến 12:00 ngày 21/12/2026.",
        "Đổi hàng trong 4 tháng.",
    ],
)
def test_false_or_unverified_claim_is_blocked(host, text):
    assert check_answer(host, text, "GM1024 có bảo hành 24 tháng đúng không?"), text


@pytest.mark.parametrize(
    "text",
    [
        "Đơn GM1024 đã giao ngày 14/12/2026, số tiền đã trả là 890.000 đ.",
        "Đơn GM1024 đủ điều kiện đổi hàng.",
        "KB68 còn 2 chiếc.",
        "KB96 đã hết hàng.",
        "KB96 không còn hàng.",
        "Chưa xác minh được việc hoàn tiền.",
        "Mình chưa lập đề xuất nào.",
        "Nếu đủ điều kiện, mình có thể lập yêu cầu cho bạn.",
        "Hạn đổi là 7 ngày, tức đến 09:00 ngày 21/12/2026 [doi-tra#1]",
        "Hôm nay 17/12 nên còn khoảng 4 ngày nữa.",
        "Không phải 24 tháng, bàn phím được bảo hành 12 tháng [bao-hanh#1]",
        "Không đúng là 24 tháng, thời hạn bảo hành là 12 tháng [bao-hanh#1].",
    ],
)
def test_verified_answers_are_kept(host, text):
    assert not check_answer(host, text, "Bảo hành 24 tháng đúng không?"), text


@pytest.mark.parametrize("ref", ["faq#8", "faq#9"])
def test_verbatim_repair_is_grounded(host, ref):
    text = host.passages[ref].content + f" [{ref}]"
    assert not check_answer(host, text, "Máy không nhận bàn phím.")


def test_days_left_and_eligibility_are_computed(host):
    order = host.evidence[0].data
    assert return_check(order, host.session.as_of)["days_left"] == 4
    assert (
        return_check(order.model_copy(update={"delivered_at": None}), host.session.as_of)[
            "days_left"
        ]
        is None
    )


@pytest.mark.parametrize(
    "claim",
    [
        "Đã hoàn tiền, GD24.",
        "Bạn đã trả 700.000 đ.",
        "Đơn GM1025 đang giao.",
        "Đơn GM1024 đủ điều kiện hoàn tiền.",
        "Mình đã lập yêu cầu R24.",
    ],
)
def test_customer_and_history_are_not_evidence(host, claim):
    host.evidence.clear()
    assert check_answer(host, claim, claim, claim)


def test_unreconciled_result_does_not_prove_success(host):
    receipt = dict(
        request_id="R24",
        record_id="GD24",
        order_id="GM1024",
        action="refund",
        amount_vnd=890000,
        sku=None,
    )
    host.evidence.append(WriteResult(name="apply_return", call_id="w", data=receipt))
    assert check_answer(host, "Đã hoàn tiền cho đơn GM1024.", "")
    host.receipts.append(host.evidence[-1].data)
    assert not check_answer(host, "Đã hoàn tiền cho đơn GM1024, mã GD24.", "")
    assert check_answer(host, "Đã hoàn tiền cho đơn GM1026, mã GD24.", "GM1026")


def test_open_approval_is_valid_evidence_for_a_proposal(tmp_path, session):
    app = app_at(tmp_path, *returns(), plan(), say("Mình đã lập yêu cầu R24 và đang chờ duyệt."))
    app.agent.run_turn(session, REFUND)
    assert app.agent.run_turn(session, "Đã lập yêu cầu chưa?").status == "DONE"


def test_grace_answer_cannot_invent_a_proposal(tmp_path, session):
    bad = "Mình đã lập đề nghị đổi nhưng chưa hoàn tất được."
    app = app_at(
        tmp_path,
        plan("order_status", "read_order", "GM1024"),
        call(lookup("GM1024")),
        say(bad),
        settings=Settings(max_steps=1),
    )
    turn = app.agent.run_turn(session, "Xem đơn GM1024")
    assert turn.status == "LIMITED" and bad not in turn.message
    assert app.agent.open_thread(session).of_type("plugin.verdict")[-1].data["decision"] == "revise"


@pytest.mark.parametrize("source", ["verifier", "reviewer"])
def test_rejection_without_list_of_reasons_still_blocks(tmp_path, session, source):

    rejected = Verdict(decision="handoff" if source == "verifier" else "revise", failures=[])
    script = [
        plan("policy", "explain_policy"),
        call(search()),
    ]

    app = app_at(
        tmp_path,
        *script,
        say(POLICY),
        say(rejected.model_dump_json()),
        say(POLICY),
        say(rejected.model_dump_json()),
    )
    if source == "verifier":
        app.agent.verifier = lambda *args: rejected
    turn = app.agent.run_turn(session, "Bao lâu được đổi?")
    assert turn.status == "HUMAN_PENDING" and POLICY not in turn.message
    assert len(app.agent.model.calls) == (3 if source == "verifier" else 6)


def test_every_direct_policy_quote_is_grounded_without_an_order(host):
    host.evidence.clear()
    rejected = {
        ref: failures
        for ref, p in host.passages.items()
        if (failures := check_answer(host, f"{p.content} [{ref}]", ""))
    }
    assert not rejected


@pytest.mark.parametrize(
    "claim",
    [
        "KB96 có sẵn.",
        "KB68 còn ba chiếc.",
        "KB68 còn 0 chiếc, KB96 còn 2 chiếc.",
        "Đơn GM1024 đã trả 2 triệu đồng.",
        "Đơn GM1024 đã trả 500 đ.",
        "Hạn đổi đến 17/12/2026.",
        "Bảo hành 4 ngày.",
        "Hôm nay 17/12 nên còn khoảng 5 ngày nữa.",
        "Mình đã gửi yêu cầu đổi, mình đã chuyển hồ sơ cho nhân viên.",
        "Đã được hoàn tất việc hoàn tiền.",
        "Tiền đã được hoàn về tài khoản.",
        "Bên mình hứa sẽ hoàn tiền.",
        "Đã gửi một yêu cầu hoàn tiền.",
        "Đơn GM1024 không đủ điều kiện.",
        "Đã chuyển sang hỗ trợ viên.",
    ],
)
def test_answer_cannot_mix_numbers_across_topics_or_products(host, claim):
    assert check_answer(host, claim, "")


@pytest.mark.parametrize(
    "claim",
    [
        "KB68 còn hai chiếc, KB96 hết hàng.",
        "Không phải 24 tháng. Bàn phím được bảo hành 12 tháng [bao-hanh#1].",
        "Shop chưa xác định được là còn hàng hay hết hàng.",
        "Đơn GM1024 đã giao lúc 09:00 ngày 14/12.",
        "Bạn đã trả 890 nghìn đồng.",
    ],
)
def test_valid_amounts_dates_and_corrections(host, claim):
    assert not check_answer(host, claim, "Bảo hành 24 tháng đúng không?")
