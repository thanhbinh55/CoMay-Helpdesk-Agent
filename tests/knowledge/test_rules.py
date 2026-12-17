import datetime as dt
import re
from pathlib import Path

import pytest

from gomay.contracts.shop import Proposal
from gomay.knowledge.retrieval import Policies
from gomay.knowledge.rules import RETURN_RULES

AT = dt.datetime.fromisoformat("2026-12-17T09:00:00+07:00")
CHUNKS = {p.chunk_id: p for p in Policies(Path("data/policies")).chunks}


def test_rules_match_documents():
    days = re.search(r"trong (\d+) ngày", CHUNKS["doi-tra#1"].content).group(1)
    assert RETURN_RULES.window == dt.timedelta(days=int(days))
    assert "kiểm nhận lỗi trước" in CHUNKS["doi-tra#2"].content
    assert "cùng mã SKU" in CHUNKS["doi-tra#3"].content
    assert "đúng số tiền thực trả một lần" in CHUNKS["hoan-tien#1"].content
    for ref in (*RETURN_RULES.exchange_refs, *RETURN_RULES.refund_refs):
        assert CHUNKS[ref].version == RETURN_RULES.version


def test_refund_refs_match_contract_example(examples):
    proposal = Proposal.model_validate(examples["Proposal"])
    assert tuple(proposal.policy_refs) == RETURN_RULES.refund_refs
    assert proposal.policy_version == RETURN_RULES.version


@pytest.mark.parametrize(
    "delta,allowed",
    [
        (dt.timedelta(0), True),
        (dt.timedelta(days=7), True),
        (dt.timedelta(days=7, seconds=1), False),
        (dt.timedelta(seconds=-1), False),
    ],
)
def test_window_boundary(delta, allowed):
    assert RETURN_RULES.within_window(AT - delta, AT) == allowed


def test_undelivered_order_is_never_in_window():
    assert not RETURN_RULES.within_window(None, AT)
