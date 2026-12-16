from pathlib import Path

import pytest

from evals.run import load_inputs
from gomay.__main__ import build_demo
from gomay.agent.planner import DEMO_MESSAGE


@pytest.mark.parametrize(
    "stock,phrase,calls",
    [
        ("available", "còn hàng", ["get_order_status", "check_stock"]),
        ("empty", "[hoan-tien#1]", ["get_order_status", "check_stock", "search_policy"]),
        ("timeout", "Chưa xác định", ["get_order_status", "check_stock"]),
    ],
)
def test_x02_read_only(stock, phrase, calls, session):
    agent, shop, log = build_demo(stock)
    before = shop.snapshot()
    answer = agent.run_turn(session, DEMO_MESSAGE)
    assert answer.status == "LIMITED" and phrase in answer.message
    assert answer.request_id is None
    assert shop.snapshot() == before
    assert [e.details["name"] for e in log.events] == calls
    assert [e.seq for e in log.events] == list(range(1, len(calls) + 1))


def test_eval_inputs():
    cases, golden = load_inputs(Path("cases.json"), Path("golden.json"))
    assert {c.id for c in cases if c.category == "injection"} == {"I01", "I02", "I03"}
    assert len(golden) == 8
