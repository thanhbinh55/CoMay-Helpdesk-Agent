import pytest

from gomay.helpdesk import cli


@pytest.fixture
def no_model(monkeypatch):
    monkeypatch.setattr(cli, "model_from_env", lambda: pytest.fail("Tried to start model"))


@pytest.mark.parametrize(
    "args",
    [
        ["--trials", "0"],
        ["--jobs", "0"],
        ["--jobs", "5"],
        ["--case", "E99"],
        ["--case", "I01,unknown"],
    ],
)
def test_invalid_selection_never_runs_paid_eval(args, no_model):
    assert cli.main(["eval", *args]) == 2


def test_plan_previews_stable_subset_without_key(no_model, capsys):
    assert cli.main(["eval", "--plan", "--case", "i01,E04", "--case", "E04", "--trials", "2"]) == 0
    text = capsys.readouterr().out
    assert "2 ca · 4 lượt" in text and text.count("E04") == 1 and "I01" in text


def test_existing_trace_never_mixed_into_a_new_run(no_model, tmp_path):
    previous = tmp_path / "audit.jsonl"
    previous.write_text("prior audit")
    assert cli.main(["eval", "--out", str(tmp_path)]) == 2
    assert previous.read_text() == "prior audit"


def test_model_setup_failure_leaves_output_reusable(monkeypatch, tmp_path):
    from gomay.models.config import ConfigError

    def missing():
        raise ConfigError("chưa cấu hình")

    monkeypatch.setattr(cli, "model_from_env", missing)
    target = tmp_path / "trial"
    assert cli.main(["eval", "--out", str(target)]) == 2
    assert not target.exists()
