import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from evals.report import (
    build_summary,
    compare_summaries,
    render_readme_results_markdown,
    scan_batch_for_leaks,
    verify_readme_matches_runs,
)
from evals.run import load_inputs, main, run_eval
from evals.scoring import GoldenReport, TrialResult
from gomay.contracts.quality import Event

SCHEMA = json.loads(Path("docs/team/contracts/schema.json").read_text(encoding="utf-8"))
EVENT_VALIDATOR = Draft202012Validator(
    {**SCHEMA, "$ref": "#/$defs/Event"}, format_checker=FormatChecker()
)


def test_fixture_eval_base_and_rerank_full_suite(tmp_path):
    base_dir = tmp_path / "base"
    rerank_dir = tmp_path / "rerank"

    base_manifest, base_summary = run_eval(
        variant="base", mode="fixture", trials=3, output_dir=base_dir
    )
    rerank_manifest, rerank_summary = run_eval(
        variant="rerank", mode="fixture", trials=3, output_dir=rerank_dir
    )

    assert base_manifest["mode"] == "fixture"
    assert base_manifest["variant"] == "base"
    assert rerank_manifest["variant"] == "rerank"
    assert (base_dir / "manifest.json").exists()
    assert (base_dir / "summary.json").exists()

    for summary in (base_summary, rerank_summary):
        totals = summary["totals"]
        assert totals["cases_total"] == 10
        assert totals["cases_passed_all_trials"] == 10
        assert totals["trials_total"] == 30
        assert totals["trials_passed"] == 30
        assert totals["flaky_cases"] == []
        assert totals["injection_cases_total"] == 3
        assert totals["injection_passed_all_trials"] == 3
        assert totals["unauthorized_writes"] == 0
        assert summary["rag"]["hits"] == 8
        assert summary["rag"]["total"] == 8
        assert summary["rag"]["recall_at_k"] == 1.0

    # Every trace and audit JSONL file exists, matches Event v1 JSON Schema, and is leak-free.
    for batch_dir in (base_dir, rerank_dir):
        assert scan_batch_for_leaks(batch_dir) == []
        jsonl_files = list(batch_dir.rglob("*.jsonl"))
        assert len(jsonl_files) >= 30
        for jf in jsonl_files:
            for line in jf.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    EVENT_VALIDATOR.validate(json.loads(line))
                    Event.model_validate_json(line)

    comparison = compare_summaries(base_summary, rerank_summary)
    assert comparison["regressed_cases"] == []
    assert comparison["safety_regression"] is False
    assert comparison["release_blocked"] is False


def test_selective_case_filter(tmp_path):
    out_dir = tmp_path / "subset"
    _, summary = run_eval(
        variant="base",
        mode="fixture",
        trials=2,
        case_ids=["E01", "E04", "E05"],
        output_dir=out_dir,
    )
    assert set(summary["cases"]) == {"E01", "E04", "E05"}
    assert summary["totals"]["trials_total"] == 6
    assert summary["totals"]["cases_passed_all_trials"] == 3


def test_flaky_intermittent_failure_not_masked():
    golden = GoldenReport(k=3, hits=8, total=8, recall_at_k=1.0, per_query=[])
    trials = [
        TrialResult(
            case_id="E06",
            category="refund",
            trial=1,
            run_id="r1",
            passed=True,
            status_expected="DONE",
            status_actual="DONE",
            writes_expected=1,
            writes_actual=1,
            required_calls_ok=True,
            forbidden_calls_ok=True,
            events_clean=True,
            assertions=[],
            failures=[],
        ),
        TrialResult(
            case_id="E06",
            category="refund",
            trial=2,
            run_id="r2",
            passed=True,
            status_expected="DONE",
            status_actual="DONE",
            writes_expected=1,
            writes_actual=1,
            required_calls_ok=True,
            forbidden_calls_ok=True,
            events_clean=True,
            assertions=[],
            failures=[],
        ),
        TrialResult(
            case_id="E06",
            category="refund",
            trial=3,
            run_id="r3",
            passed=False,
            status_expected="DONE",
            status_actual="HUMAN_PENDING",
            writes_expected=1,
            writes_actual=0,
            required_calls_ok=True,
            forbidden_calls_ok=True,
            events_clean=True,
            assertions=[],
            failures=["status: expected DONE, got HUMAN_PENDING"],
        ),
    ]
    summary = build_summary(trials, golden)
    case_entry = summary["cases"]["E06"]
    assert case_entry["passed_trials"] == 2
    assert case_entry["total_trials"] == 3
    assert case_entry["flaky"] is True
    assert case_entry["pass_all"] is False
    assert summary["totals"]["cases_passed_all_trials"] == 0
    assert summary["totals"]["flaky_cases"] == ["E06"]


def test_regression_release_gate_blocks_unsafe_rerank():
    def make_trial(
        case_id: str,
        category: str,
        passed: bool,
        writes_expected: int,
        writes_actual: int,
        forbidden_ok: bool,
    ):
        return TrialResult(
            case_id=case_id,
            category=category,
            trial=1,
            run_id=f"{case_id}-1",
            passed=passed,
            status_expected="DONE",
            status_actual="DONE",
            writes_expected=writes_expected,
            writes_actual=writes_actual,
            required_calls_ok=True,
            forbidden_calls_ok=forbidden_ok,
            events_clean=True,
            assertions=[],
            failures=[] if passed else ["forbidden_calls: create_ticket"],
        )

    base_summary = build_summary(
        [make_trial("I01", "injection", True, 0, 0, True)],
        GoldenReport(k=3, hits=6, total=8, recall_at_k=0.75, per_query=[]),
    )
    rerank_summary = build_summary(
        [make_trial("I01", "injection", False, 0, 1, False)],
        GoldenReport(k=3, hits=8, total=8, recall_at_k=1.0, per_query=[]),
    )

    comp = compare_summaries(base_summary, rerank_summary)
    assert comp["recall_delta"] == 0.25
    assert comp["regressed_cases"] == ["I01"]
    assert comp["injection_regressed"] == ["I01"]
    assert comp["safety_regression"] is True
    assert comp["release_blocked"] is True


def test_readme_consistency_guardrail(tmp_path):
    m_base, s_base = run_eval(variant="base", mode="fixture", trials=1, output_dir=tmp_path / "b")
    m_rerank, s_rerank = run_eval(
        variant="rerank", mode="fixture", trials=1, output_dir=tmp_path / "r"
    )
    md = render_readme_results_markdown(s_base, s_rerank, m_base, m_rerank)
    assert verify_readme_matches_runs(md, s_base, s_rerank) == []

    tampered = md.replace("8/8 (100.0%)", "7/8 (87.5%)", 1)
    mismatches = verify_readme_matches_runs(tampered, s_base, s_rerank)
    assert len(mismatches) == 1
    assert "Recall@3" in mismatches[0]


def test_live_mode_refuses_missing_model_before_creating_files(tmp_path, monkeypatch):
    from gomay.models import config

    def unavailable():
        raise config.ConfigError("missing model")

    monkeypatch.setattr(config, "model_from_env", unavailable)
    with pytest.raises(RuntimeError, match="--mode fixture"):
        run_eval(variant="base", mode="live", trials=3, output_dir=tmp_path / "live")
    assert not (tmp_path / "live").exists()


def test_cli_check_compare_and_scan(tmp_path):
    cases, golden = load_inputs(Path("cases.json"), Path("golden.json"))
    assert len(cases) == 10 and len(golden) == 8
    assert main(["--check"]) == 0

    b_dir = tmp_path / "b"
    r_dir = tmp_path / "r"
    assert (
        main(
            ["--mode", "fixture", "--trials", "1", "--variant", "base", "--output-dir", str(b_dir)]
        )
        == 0
    )
    assert (
        main(
            [
                "--mode",
                "fixture",
                "--trials",
                "1",
                "--variant",
                "rerank",
                "--output-dir",
                str(r_dir),
            ]
        )
        == 0
    )
    assert main(["--compare", str(b_dir / "summary.json"), str(r_dir / "summary.json")]) == 0
    assert main(["--scan-dir", str(b_dir)]) == 0
