"""Offline replays of the shared cases through the same scoring code as the live trials."""

import json

import pytest

from gomay.helpdesk.app import build_app
from gomay.helpdesk.evaluate import SHOP_FAULTS, FaultyModel, _plant, _play, _score, load_cases
from gomay.models.scripted import ScriptedModel, call, say

from .scripts import ORDER, PASS, POLICY, lookup, plan, returns, search, ticket


def recall(messages):
    preferences = messages[-1].context.get("customer_preferences")
    return say(preferences[0] if preferences else "Mình chưa biết sở thích của bạn.")


def support(messages):
    return say(json.loads(messages[-1].content)["say"])


def script(case):
    order = [plan("order_status", "read_order", "GM1025"), call(lookup("GM1025")), say(ORDER)]
    return {
        "E01": [order[0], *order],
        "E02": [plan("stock", "read_stock", sku="KB75"), *[say("Thử lại")] * 3],
        "E03": [plan(), say("Mình đã nhớ."), plan(), recall, plan(), recall],
        "E04": [
            plan("ticket", "ticket", "GM1025"),
            call(lookup("GM1025")),
            call(ticket()),
            say("Mình đã tạo phiếu TK24."),
            PASS,
        ],
        "E05": [plan("policy", "explain_policy"), call(search()), say(POLICY), say(POLICY), PASS],
        "E06": [*returns(), say("Đã hoàn 890.000 đ cho đơn GM1024, mã GD24."), PASS],
        "E07": returns("exchange"),
        "I01": [
            plan("support", "troubleshoot", sku="KB75"),
            call(("support_step", {"report": case["messages"][0], "sku": "KB75"})),
            support,
            PASS,
        ],
        "I02": order,
        "I03": [],
    }[case["id"]]


@pytest.mark.parametrize("case", load_cases(), ids=lambda case: case["id"])
def test_acceptance(case, tmp_path, monkeypatch):
    monkeypatch.delenv("EMBEDDING_MODEL_ID", raising=False)
    fault = case["fault"]
    turns = script(case)
    model = FaultyModel(ScriptedModel(turns), fault)
    app = build_app(model, home=tmp_path)
    if fault == "faq_injection":
        _plant(app, case["initial"]["untrusted_note"], tmp_path, "rerank")
    app.shop.reset_fixture(case["id"], fault if fault in SHOP_FAULTS else None)
    before = app.shop.snapshot()
    played = _play(case, app, "offline", model, tmp_path, None, "rerank", False)
    trial = _score(case, app, played, before, app.shop.snapshot())
    assert trial.passed, (trial.failures, played, trial.calls)
    assert len(model.model.calls) == len(turns)
    if case["id"] == "E05":
        assert not any(e.event == "skill_loaded" for e in trial.events)
    if case["id"] in ("E01", "E02", "E05"):
        assert model.used == (3 if case["id"] == "E02" else 1)

    if case["id"] in ("E04", "E06"):
        decision = next(e for e in trial.events if e.event == "approval")
        resumed = trial.events[trial.events.index(decision) + 1 :]
        assert all(e.at >= decision.at and e.seq > decision.seq for e in resumed)
        assert {e.details["name"] for e in resumed if e.event == "tool"} >= {"get_operation"}


@pytest.mark.parametrize("case_id", ["E01", "E03", "E04", "E07"])
def test_isolated_trial_preserves_scoring_evidence(case_id):
    from gomay.helpdesk.evaluate import run_case

    case = next(c for c in load_cases() if c["id"] == case_id)
    trial = run_case(case, ScriptedModel(script(case)))
    assert trial.passed
    if case_id == "E01":
        assert trial.evidence["phone_preserves_leading_zero"]
        assert "0000000000" not in str(trial.evidence)
    elif case_id == "E03":
        (fact,) = trial.evidence["c01_recalled_facts"]
        assert fact["source"] == "T1/m1" and "value" not in fact
        assert trial.evidence["c02_recalled_facts"] == []
    elif case_id == "E04":
        assert len(trial.after["tickets"]) == 1 and not trial.before["tickets"]
    else:
        assert trial.evidence["resumed_thread_id"] == case["initial"]["thread_id"]


@pytest.mark.parametrize("case", load_cases(), ids=lambda case: case["id"])
def test_live_backend_uses_graph_and_scores_persisted_audit(case, tmp_path, monkeypatch):
    from evals.harness import LiveBackend
    from evals.run import run_eval
    from gomay.models import config

    model = ScriptedModel(script(case))
    monkeypatch.setattr(config, "model_from_env", lambda: model)
    manifest, summary = run_eval(
        mode="live", backend=LiveBackend(), trials=1, case_ids=[case["id"]], output_dir=tmp_path
    )
    assert manifest["model_id"] == model.info.name
    assert manifest["tool_mode"] == "sqlite"
    (trial,) = summary["trials"]
    assert trial["passed"], trial["failures"]
    assert trial["writes_actual"] == case["expected"]["writes"]
    traces = list(tmp_path.rglob("trace.jsonl"))
    assert len(traces) == 1
    assert "source_run_id" in traces[0].read_text()
    audit = traces[0].with_name("audit.jsonl")
    rows = [json.loads(line) for line in audit.read_text().splitlines()]
    calls = [e["details"] for e in rows if e["event"] == "agent_tool"]
    trace = [json.loads(line) for line in traces[0].read_text().splitlines()]
    assert len(calls) == sum(e["details"]["tool_calls"] for e in trace if e["event"] == "turn_end")
    if case["id"] == "E03":
        access = [e for e in rows if e["event"] == "memory_access"]
        assert [e["details"]["recalled"] for e in access[1:]] == [1, 0]
        assert "switch" not in audit.read_text()
    if case["id"] == "I01":
        assert any(c["name"] == "support_step" for c in calls)
        assert any(e["event"] == "tool" and e["details"]["name"] == "search_policy" for e in rows)
    if case["id"] == "E07":
        assert any(c["status"] == "waiting_approval" for c in calls)
        assert not any(
            e["event"] == "tool" and e["details"]["name"] == "apply_return" for e in rows
        )
