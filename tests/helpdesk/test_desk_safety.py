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


def test_only_assignee_can_release_and_history_follows_next_staff(desk, session):
    desk.open(session, "x", "x")
    desk.claim("H1", "S01")
    desk.reply("H1", "S01", "Đã tiếp nhận")
    with pytest.raises(DeskError):
        desk.release("H1", "S02")
    assert desk.release("H1", "S01").assigned_to is None
    assert desk.claim("H1", "S02").assigned_to == "S02"
    assert desk.unread(session) == [("S01", "Đã tiếp nhận")]


def test_transfer_cuts_off_previous_owner_without_enabling_bot(desk, session):
    desk.open(session, "lỗi", "x")
    desk.claim("H1", "S01")
    with pytest.raises(DeskError):
        desk.transfer("H1", "S02", "M01")
    assert desk.transfer("H1", "S01", "M01").status == "HUMAN_ACTIVE"
    with pytest.raises(DeskError):
        desk.reply("H1", "S01", "Tin cũ")
    desk.reply("H1", "M01", "Đã nhận")
    assert desk.unread(session) == [("M01", "Đã nhận")]


def test_internal_notes_are_redacted_and_follow_owner_only(desk, session):
    desk.open(session, "x", "Yêu cầu")
    desk.claim("H1", "S01")
    desk.add_note("H1", "S01", "Chờ kiểm tra 0901234567")
    desk.transfer("H1", "S01", "M01")
    with pytest.raises(DeskError):
        desk.notes("H1", "S01")
    (note,) = desk.notes("H1", "M01")
    assert note["staff"] == "S01" and "0901234567" not in note["body"]
    assert not desk.unread(session) and desk.current(session).summary == "Yêu cầu"


def test_reply_history_does_not_mark_as_read(desk, session):
    desk.open(session, "x", "x")
    desk.claim("H1", "S02")
    desk.reply("H1", "S02", "Xin chào")
    assert not desk.reply_history("H1", "S02")[0]["seen"]
    with pytest.raises(DeskError):
        desk.reply_history("H1", "M01")
    assert desk.unread(session) == [("S02", "Xin chào")]
    assert desk.reply_history("H1", "S02")[0]["seen"]


def test_next_prioritizes_unknown_operations_and_skips_active(desk, session):
    desk.open(session, "x", "x")
    desk.open(session.model_copy(update={"thread_id": "T99"}), "x", "x", request_id="R24")
    assert desk.next_case("M01").case_id == "H2"
    assert desk.next_case("S01").case_id == "H1"
    assert desk.next_case("S02") is None


def test_workload_excludes_resolved_cases_and_customer_data(desk, session):
    desk.open(session, "x", "private")
    desk.claim("H1", "S01")
    desk.open(session.model_copy(update={"thread_id": "T99"}), "x", "private")
    assert desk.workload() == {"waiting": 1, "active": {"S01": 1}}
    desk.resolve("H1", "S01")
    assert desk.workload() == {"waiting": 1, "active": {}}


def test_closing_an_unsettled_case_cannot_bypass_freeze(desk, session):
    desk.open(session, "x", "x", request_id="R24")
    desk.claim("H1", "S01")
    with pytest.raises(DeskError, match="đối soát"):
        desk.resolve("H1", "S01")
    assert desk.unsettled_request(session.customer_id) == "R24"
