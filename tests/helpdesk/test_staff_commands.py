import pytest

from gomay.helpdesk import cli
from gomay.helpdesk.desk import StaffDesk


@pytest.fixture
def staff_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GOMAY_STAFF_TOKEN", "local")
    monkeypatch.setattr(cli, "load_env", lambda: None)
    monkeypatch.setattr(cli, "getpass", lambda _: "local")
    monkeypatch.setattr(cli, "model_from_env", lambda: pytest.fail("unexpected model"))

    def run(*args):
        code = cli.main(["--home", str(tmp_path), "staff", *args, "--actor", "S01"])
        captured = capsys.readouterr()
        return code, captured.out + captured.err

    return run


def test_case_operations_work_without_model_key(staff_cli, tmp_path, session):
    desk = StaffDesk(tmp_path / "desk.db")
    desk.open(session, "x", "Xử lý")
    for args in [
        ("list",),
        ("next",),
        ("note", "H1", "cáp lỗi"),
        ("notes", "H1"),
        ("reply", "H1", "Chào"),
        ("replies", "H1"),
        ("transfer", "H1", "S02"),
    ]:
        assert staff_cli(*args)[0] == 0
    assert desk.current(session).assigned_to == "S02"


def test_my_queue_hides_other_assignments(staff_cli, tmp_path, session):
    desk = StaffDesk(tmp_path / "desk.db")
    desk.open(session, "x", "Máy lỗi")
    desk.claim("H1", "S01")
    desk.open(session.model_copy(update={"thread_id": "T22"}), "x", "Không hiện")
    desk.claim("H2", "S02")
    code, text = staff_cli("mine")
    assert code == 0 and "Máy lỗi" in text and "Không hiện" not in text


def test_conversation_requires_ownership_and_only_shows_dialogue(staff_cli, tmp_path, session):
    from gomay.models.scripted import say

    from .scripts import app_at, plan

    app = app_at(tmp_path, plan(), say("Chào bạn"))
    app.graph.run_turn(session, "Xin chào")
    app.agent.desk.open(session, "x", "x")
    assert staff_cli("conversation", "H1")[0] == 2
    staff_cli("claim", "H1")
    code, text = staff_cli("conversation", "H1")
    assert code == 0 and "Xin chào" in text and "Chào bạn" in text and "plugin." not in text


def test_inspect_reads_pending_proposal_without_mutation(staff_cli, tmp_path, session):
    from .scripts import REFUND, app_at, returns

    app = app_at(tmp_path, *returns())
    pending = app.graph.run_turn(session, REFUND)
    code, text = staff_cli("inspect", pending.request_id)
    assert code == 0 and "GM1024" in text and "890000" in text and "Chưa có" in text
    assert app.shop.decision(pending.request_id) is None
