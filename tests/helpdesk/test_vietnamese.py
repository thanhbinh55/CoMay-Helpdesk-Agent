import pytest

from .scripts import app_at


@pytest.mark.parametrize(
    "term", ["mat khau", "ma OTP", "MẬT KHẨU", "mật\u200b khẩu", "khoá API", "access_token"]
)
def test_credentials_never_enter_model_or_session(term, tmp_path, session):
    app = app_at(tmp_path)
    turn = app.graph.run_turn(session, term + " của tôi là canaryprivate")
    assert turn.status == "DENIED"
    assert not app.agent.model.calls and "canaryprivate" not in str(
        app.agent.open_thread(session).events
    )
