"""Verify the published benchmark without a model key or network access."""

import hashlib
import json
import re
from pathlib import Path

from evals.report import (
    build_summary,
    compare_batches,
    render_readme_results_markdown,
    scan_batch_for_leaks,
)
from evals.run import load_inputs
from evals.scoring import GoldenReport, TrialResult
from gomay.quality.events import load_jsonl


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_published_results_match_readme_and_logs():
    readme = Path("README.md").read_text(encoding="utf-8")
    (sha,) = re.findall(r"<!-- eval-mode:live sha:([a-f0-9]+) -->", readme)
    root = Path("runs/published") / sha
    suite, queries = load_inputs(Path("cases.json"), Path("golden.json"))
    inputs = [item.model_dump(mode="json") for item in [*suite, *queries]]
    digest = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
    assert not scan_batch_for_leaks(root)
    comparison = compare_batches(root / "base/summary.json", root / "rerank/summary.json")
    assert comparison == read(root / "comparison.json")
    manifests, summaries = [], []
    for variant in ("base", "rerank"):
        batch = root / variant
        meta, summary = read(batch / "manifest.json"), read(batch / "summary.json")
        assert meta["mode"] == "live" and meta["git_sha"] == sha
        assert meta["variant"] == variant and meta["git_dirty"] is False
        assert meta["k"] == meta["trials_per_case"] == 3
        assert meta["suite_sha256"] == digest
        trials = [TrialResult.model_validate(t) for t in summary["trials"]]
        assert [(t.case_id, t.trial) for t in trials] == [
            (c.id, i) for c in suite for i in range(1, 4)
        ]
        golden = GoldenReport.model_validate(summary["rag"])
        assert golden.k == 3 and golden.total == len(queries) == len(golden.per_query)
        for result, expected in zip(golden.per_query, queries, strict=True):
            assert (result.id, result.expected_chunk_id) == (
                expected.id,
                expected.expected_chunk_id,
            )
            assert result.hit == (expected.expected_chunk_id in result.retrieved_chunk_ids[:3])
        assert golden.hits == sum(q.hit for q in golden.per_query)
        assert golden.recall_at_k == golden.hits / golden.total
        assert build_summary(trials, golden) == summary
        for trial in trials:
            assert trial.run_id == f"{trial.case_id}-t{trial.trial}-{variant}"
            directory = batch / trial.case_id / f"trial-{trial.trial}" / trial.run_id
            rows = []
            for channel in ("trace", "audit"):
                events = load_jsonl(directory / f"{channel}.jsonl")
                assert events and all(
                    e.channel == channel and e.run_id == trial.run_id for e in events
                )
                rows.extend(events)
            assert sorted(e.seq for e in rows) == list(range(1, len(rows) + 1))
            assert sum(e.event == "agent_tool" for e in rows) == sum(
                e.details["tool_calls"] for e in rows if e.event == "turn_end"
            )
        manifests.append(meta)
        summaries.append(summary)
    assert render_readme_results_markdown(*summaries, *manifests) in readme


def test_advanced_evidence_demonstrates_mcp_and_staff_handoff():
    root = Path("runs/published/advanced")
    assert not scan_batch_for_leaks(root)
    result = read(root / "result.json")
    mcp = load_jsonl(root / "F9/trace.jsonl")
    shop = load_jsonl(root / "F9/audit.jsonl")
    call = result["F9"]["call_id"]
    assert any(e.event == "mcp" and e.call_id == call and e.details["ok"] for e in mcp)
    assert any(
        e.event == "tool" and e.call_id == call and e.details["name"] == "get_order_status"
        for e in shop
    )
    for scenario in ("F10-check", "F10-review"):
        trace = load_jsonl(root / scenario / "trace.jsonl")
        audit = load_jsonl(root / scenario / "audit.jsonl")
        assert any(e.event == "handoff" for e in audit)
        assert [e.details["decision"] for e in trace if e.event == "verifier_check"] == [
            "revise",
            "handoff",
        ]
        if scenario == "F10-review":
            assert [e.details["decision"] for e in trace if e.event == "review"] == [
                "revise",
                "revise",
            ]
        assert result[scenario]["status"] == ["HUMAN_PENDING", "HUMAN_ACTIVE", "RESOLVED"]
        assert result[scenario]["received"][0][0] == result[scenario]["staff"]
