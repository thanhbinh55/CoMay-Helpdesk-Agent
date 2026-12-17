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
