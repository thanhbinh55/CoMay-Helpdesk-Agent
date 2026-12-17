from gomay.helpdesk.cli import _command

from .scripts import REFUND, app_at, returns


def test_requests_are_thread_and_customer_scoped(tmp_path, session, capsys):
    app = app_at(tmp_path, *returns())
    rid = app.graph.run_turn(session, REFUND).request_id
    _command(app, session, "/requests")
    assert rid in capsys.readouterr().out
    for change in (dict(thread_id="OTHER"), dict(customer_id="C02")):
        _command(app, session.model_copy(update=change), "/requests")
        assert rid not in capsys.readouterr().out


def test_customer_only_sees_public_case_status(tmp_path, session, capsys):
    app = app_at(tmp_path)
    app.agent.desk.open(session, "internal", "sensitive")
    _command(app, session, "/case")
    text = capsys.readouterr().out
    assert "H1" in text and "sensitive" not in text
    app.agent.desk.claim("H1", "S01")
    _command(app, session, "/case")
    assert "S01" in capsys.readouterr().out
