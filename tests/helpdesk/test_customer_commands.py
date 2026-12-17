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


def test_usage_is_read_only_and_survives_restart(tmp_path, session, capsys):
    from gomay.models.scripted import say

    from .scripts import plan

    app_at(tmp_path, plan(), say("Chào")).graph.run_turn(session, "Chào")
    fresh = app_at(tmp_path)
    _command(fresh, session, "/usage")
    assert "1 lượt" in capsys.readouterr().out and not fresh.agent.model.calls


def test_history_only_shows_final_answers_not_bad_drafts(tmp_path, session, capsys):
    from gomay.models.scripted import call, say

    from .scripts import PASS, POLICY, plan, search

    app = app_at(
        tmp_path,
        plan("policy", "explain_policy"),
        call(search()),
        say(POLICY.replace("7 ngày", "30 ngày")),
        say(POLICY),
        PASS,
    )
    app.graph.run_turn(session, "Đổi hàng trong bao lâu?")
    _command(app, session, "/history")
    text = capsys.readouterr().out
    assert "7 ngày" in text and "30 ngày" not in text


def test_source_resolves_only_refs_in_a_final_answer(tmp_path, session, capsys):
    from gomay.models.scripted import call, say

    from .scripts import PASS, POLICY, plan, search

    app = app_at(tmp_path, plan("policy", "explain_policy"), call(search()), say(POLICY), PASS)
    app.graph.run_turn(session, "Đổi hàng trong bao lâu?")
    _command(app, session, "/source [doi-tra#1]")
    assert "doi-tra.md" in capsys.readouterr().out
    _command(app, session, "/source faq#1")
    assert "Không có" in capsys.readouterr().out


def test_undo_does_not_hide_a_pending_request(tmp_path, session, capsys):
    app = app_at(tmp_path, *returns())
    app.graph.run_turn(session, REFUND)
    _command(app, session, "/undo")
    assert "chờ duyệt" in capsys.readouterr().out
    assert not app.agent.open_thread(session).of_type("history.rewound")


def test_memory_shows_usable_keys_and_omits_expired_preferences(tmp_path, session, capsys):
    from datetime import timedelta

    app = app_at(tmp_path)
    app.agent.memory.observe(session, "Nhớ giúp mình thích switch êm", 1)
    _command(app, session, "/memory")
    assert "switch_pref" in capsys.readouterr().out
    later = session.model_copy(update={"as_of": session.as_of + timedelta(days=900)})
    _command(app, later, "/memory")
    assert "switch_pref" not in capsys.readouterr().out


def test_forget_all_needs_confirmation_and_is_customer_scoped(tmp_path, session):
    app = app_at(tmp_path)
    other = session.model_copy(update={"customer_id": "C02"})
    for person in (session, other):
        app.agent.memory.observe(person, "Nhớ giúp mình thích switch êm", 1)
    _command(app, session, "/forget-all")
    assert app.agent.memory.current(session)
    _command(app, session, "/forget-all CONFIRM")
    assert not app.agent.memory.current(session)
    assert app.agent.memory.current(other)


def test_recall_preview_uses_the_real_filter_without_logging_a_turn(tmp_path, session, capsys):
    app = app_at(tmp_path)
    app.agent.memory.observe(session, "Nhớ giúp mình thích switch êm", 1)
    _command(app, session, "/recall mình thích switch nào?")
    assert "êm" in capsys.readouterr().out
    _command(app, session, "/recall KB75 còn hàng không?")
    assert "êm" not in capsys.readouterr().out
    assert not app.agent.model.calls and not app.agent.threads.list()


def test_compact_uses_the_selected_thread(tmp_path, session, capsys, monkeypatch):
    app = app_at(tmp_path)
    seen = []
    monkeypatch.setattr(app.agent, "compact", lambda s: seen.append(s) or True)
    _command(app, session, "/compact")
    assert seen == [session] and "Đã rút gọn" in capsys.readouterr().out
