import pytest

from gomay.helpdesk.desk import StaffDesk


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
