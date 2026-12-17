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
