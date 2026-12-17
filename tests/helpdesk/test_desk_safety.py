import pytest

from gomay.helpdesk.desk import DeskError, StaffDesk


@pytest.fixture
def desk(tmp_path):
    return StaffDesk(tmp_path / "desk.db")


def test_handoff_minimizes_private_data_at_rest(desk, session):
    case = desk.open(
        session, "Hỏi qua 0901234567", "khach@example.com", headers={"Cookie": "canary-cookie"}
    )
    assert case == desk.current(session)
    for private in (b"0901234567", b"khach@example.com", b"canary-cookie"):
        assert private not in desk.path.read_bytes()


@pytest.mark.parametrize(
    "message", ["Email test@example.com", "Số 0901234567", "x" * 4001, "xin\x1b[2Jchào"]
)
def test_reject_unsafe_reply_without_delivery(desk, session, message):
    case = desk.open(session, "kỹ thuật", "lỗi cáp")
    desk.claim(case.case_id, "S01")
    with pytest.raises(DeskError):
        desk.reply(case.case_id, "S01", message)
    assert not desk.unread(session)


@pytest.mark.parametrize("bad", ["H01", "H١", "H0", "H9223372036854775808", "H" + "9" * 5000])
def test_invalid_case_id_cannot_alias_another_or_overflow(desk, session, bad):
    desk.open(session, "x", "x")
    with pytest.raises(DeskError):
        desk.claim(bad, "S01")
    assert desk.current(session).status == "HUMAN_PENDING"


def test_multiple_handoffs_keep_distinct_reasons_and_unsettled_request(desk, session):
    desk.open(session, "x", "Cáp lỗi", request_id="R24", failures=[{"rule": "A"}])
    again = desk.open(session, "y", "Thêm lỗi", failures=[{"rule": "A"}, {"rule": "B"}])
    assert again.details == {"request_id": "R24", "failures": [{"rule": "A"}, {"rule": "B"}]}
