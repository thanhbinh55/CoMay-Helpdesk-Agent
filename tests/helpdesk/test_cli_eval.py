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
