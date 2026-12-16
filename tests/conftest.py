import json
from pathlib import Path

import pytest

from gomay.contracts.agent import Session


@pytest.fixture
def examples():
    return json.loads(Path("docs/team/contracts/examples.json").read_text(encoding="utf-8"))


@pytest.fixture
def session(examples):
    return Session.model_validate(examples["Session"])
