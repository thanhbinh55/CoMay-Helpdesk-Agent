"""The command line end to end, with a scripted model in place of the real one."""

import pytest

from gomay.helpdesk import cli
from gomay.models.scripted import ScriptedModel, say

from .scripts import PASS, returns

AS_OF = ["--as-of", "2026-12-17T09:00"]


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GOMAY_MANAGER_TOKEN", "local-test")
    monkeypatch.setenv("GOMAY_STAFF_TOKEN", "local-test")
    monkeypatch.setattr(cli, "load_env", lambda: None)
    monkeypatch.setattr(cli, "getpass", lambda _: "local-test")

    def command(*args, script=()):
        monkeypatch.setattr(cli, "model_from_env", lambda: ScriptedModel(list(script)))
        code = cli.main(["--home", str(tmp_path), *AS_OF, *args])
        out = capsys.readouterr()
        return code, out.out + out.err

    return command


def test_refund_from_request_to_receipt(run):
    assert run("seed")[0] == 0
    code, text = run(
        "ask",
        "--thread",
        "T1",
        "--steps",
        "Hoàn tiền cho đơn lỗi GM1024 giúp tôi.",
        script=returns(),
    )
    assert code == 0 and "[WAIT_APPROVAL]" in text and "chờ duyệt R24" in text
    assert "R24 · C01/T1 · apply_return" in run("staff", "list", "--actor", "S01")[1]

    code, text = run("staff", "approve", "R24", "--actor", "S01")
    assert code == 2 and "cần quản lý duyệt" in text
    done = [say("Đã hoàn 890.000 đ cho đơn GM1024, mã GD24."), PASS]
    code, text = run("staff", "approve", "R24", "--actor", "M01", script=done)
    assert code == 0 and "[DONE]" in text and "GD24" in text
    assert "Không có yêu cầu R24 đang chờ" in run("staff", "approve", "R24", "--actor", "M01")[1]
    assert "không bị ngắt" in run("staff", "resume", "R24", "--actor", "M01")[1]

    assert "C01.T1" in run("sessions")[1]
    assert "quyết định R24: allowed bởi M01" in run("trace", "C01.T1")[1]


def test_unknown_staff_and_missing_key_are_explained(run, monkeypatch, capsys, tmp_path):
    assert "Không có nhân viên X99" in run("staff", "list", "--actor", "X99")[1]
    monkeypatch.undo()
    for name in ("API_KEY", "FITAI_API_KEY", "DEPLOY_API_KEY", "MODEL_API_KEY", "GOMAY_PROVIDER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("gomay.models.config.load_env", lambda: None)
    assert cli.main(["--home", str(tmp_path), "ask", "chào"]) == 2
    assert "Chưa có khóa model" in capsys.readouterr().err


def test_search_shows_the_answer_and_where_it_comes_from(run):
    code, text = run("search", "đổi hàng trong bao lâu")
    assert code == 0 and "[doi-tra#1]" in text and "data/policies/doi-tra.md:4" in text
