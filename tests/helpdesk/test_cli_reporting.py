from gomay.helpdesk import cli
from gomay.helpdesk.desk import StaffDesk


def test_inbox_requires_explicit_ack_and_scopes_customer(tmp_path, session, capsys):
    desk = StaffDesk(tmp_path / "desk.db")
    desk.open(session, "x", "x")
    desk.claim("H1", "S01")
    desk.reply("H1", "S01", "Đã nhận ca")

    def read(customer, *options):
        assert (
            cli.main(
                [
                    "--home",
                    str(tmp_path),
                    "inbox",
                    "--customer",
                    customer,
                    "--thread",
                    session.thread_id,
                    *options,
                ]
            )
            == 0
        )
        return capsys.readouterr().out

    assert "Đã nhận" not in read("C02", "--mark-read")
    assert "Đã nhận" in read(session.customer_id)
    assert "Đã nhận" in read(session.customer_id, "--mark-read")
    assert "Đã nhận" not in read(session.customer_id)


def test_usage_summary_hides_titles_and_matches_exact_customer(tmp_path, capsys):
    from gomay.harness.session import SessionStore

    store = SessionStore(tmp_path / "threads")
    for name in ["C01.T1", "C01.T2", "C010.T1"]:
        thread = store.open(name)
        thread.start_turn("riêng")
        thread.append("user.message", content="riêng", context={})
    assert cli.main(["--home", str(tmp_path), "sessions", "--customer", "C01", "--usage"]) == 0
    text = capsys.readouterr().out
    assert "2 hội thoại" in text and "riêng" not in text


def test_trace_filters_to_a_turn_without_printing_conversation(tmp_path, capsys):
    from gomay.harness.session import SessionStore

    thread = SessionStore(tmp_path / "threads").open("C01.T1")
    thread.start_turn("nội dung khách")
    thread.append("user.message", content="nội dung khách", context={})
    thread.append("step.started")
    command = ["--home", str(tmp_path), "trace", "C01.T1", "--steps-only", "--turn"]
    assert cli.main([*command, "1"]) == 0
    out = capsys.readouterr()
    assert "nội dung khách" not in out.out + out.err and "bước" in out.err
    assert cli.main([*command, "7"]) == 2


def test_disconnected_command_does_not_leak_transport_internals(monkeypatch, capsys):
    def unavailable(*args, **kwargs):
        raise ConnectionError("raw-transport-canary")

    monkeypatch.setattr(cli, "_app", unavailable)
    assert cli.main(["ask", "hi"]) == 2
    output = capsys.readouterr().err
    assert "Mất kết nối" in output and "canary" not in output
