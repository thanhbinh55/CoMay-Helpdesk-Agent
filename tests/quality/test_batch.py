import json
from pathlib import Path

import pytest

from evals.run import load_inputs, run_eval


def test_unsafe_case_cannot_escape_batch_directory(tmp_path):
    cases = json.loads(Path("cases.json").read_text())
    cases[0]["id"] = "../other"
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(cases))
    with pytest.raises(ValueError, match="Mã ca"):
        load_inputs(path, Path("golden.json"))


def test_rerun_cannot_append_to_a_completed_batch(tmp_path):
    options = dict(mode="fixture", trials=1, output_dir=tmp_path, case_ids=["E01"])
    run_eval(**options)
    assert not (tmp_path / ".running").exists()
    original = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match="đã có dữ liệu"):
        run_eval(**options)
    assert all(path.read_bytes() == data for path, data in original.items())


def test_model_outage_preserves_trace_but_cannot_publish_a_score(tmp_path, monkeypatch):
    from gomay.models import config
    from gomay.models.base import ModelError
    from gomay.models.scripted import ScriptedModel

    model = ScriptedModel([ModelError("rate_limit", "unavailable")], repeat_last=True)
    monkeypatch.setattr(config, "model_from_env", lambda: model)
    with pytest.raises(RuntimeError, match="E05-t1-base"):
        run_eval(mode="live", trials=3, case_ids=["E05"], output_dir=tmp_path)
    assert (tmp_path / ".running").exists()
    assert list(tmp_path.rglob("trace.jsonl"))
    assert not (tmp_path / "summary.json").exists()


def test_parallel_trials_are_isolated_and_reported_in_suite_order(tmp_path):
    _, summary = run_eval(
        mode="fixture", trials=2, jobs=3, case_ids=["E01", "E04"], output_dir=tmp_path
    )
    assert [t["run_id"] for t in summary["trials"]] == [
        "E01-t1-base",
        "E01-t2-base",
        "E04-t1-base",
        "E04-t2-base",
    ]
    assert len(list(tmp_path.rglob("audit.jsonl"))) == 4
    assert summary["totals"]["trials_passed"] == 4


def test_missing_audit_on_disk_cannot_fall_back_to_memory(tmp_path, monkeypatch):
    from evals.harness import FixtureBackend

    backend = FixtureBackend()
    original = backend.run_case

    def lose_audit(*args, **kwargs):
        result = original(*args, **kwargs)
        (kwargs["run_dir"] / "audit.jsonl").unlink()
        return result

    monkeypatch.setattr(backend, "run_case", lose_audit)
    with pytest.raises(RuntimeError, match="audit"):
        run_eval(mode="fixture", backend=backend, trials=1, case_ids=["E01"], output_dir=tmp_path)
    assert not (tmp_path / "summary.json").exists()


def test_comparison_refuses_incomplete_or_inconsistent_measurements(tmp_path):
    from evals.report import compare_batches

    paths = []
    for variant in ("base", "rerank"):
        dest = tmp_path / variant
        run_eval(mode="fixture", variant=variant, trials=1, case_ids=["E05"], output_dir=dest)
        paths.append(dest / "summary.json")
    assert not compare_batches(*paths)["release_blocked"]
    path = tmp_path / "rerank" / "manifest.json"
    original = json.loads(path.read_text())
    for key in ("git_sha", "model_id", "suite_sha256", "prompt_version", "trials_per_case", "k"):
        path.write_text(json.dumps({**original, key: "changed"}))
        with pytest.raises(ValueError, match=key):
            compare_batches(*paths)
    (path.parent / ".running").touch()
    with pytest.raises(ValueError, match="chưa hoàn tất"):
        compare_batches(*paths)


def test_evaluation_keeps_empty_channels_without_inventing_events(tmp_path):
    run_eval(mode="fixture", trials=1, case_ids=["E03", "I03"], output_dir=tmp_path)
    for case, empty in (("E03", "audit"), ("I03", "trace")):
        (run,) = (tmp_path / case / "trial-1").iterdir()
        assert {file.name for file in run.iterdir()} == {"trace.jsonl", "audit.jsonl"}
        assert (run / f"{empty}.jsonl").read_bytes() == b""


def test_even_an_empty_channel_cannot_be_lost(tmp_path, monkeypatch):
    from evals.harness import FixtureBackend

    backend = FixtureBackend()
    original = backend.run_case

    def drop_empty(*args, **kwargs):
        result = original(*args, **kwargs)
        (kwargs["run_dir"] / "audit.jsonl").unlink()
        return result

    monkeypatch.setattr(backend, "run_case", drop_empty)
    with pytest.raises(RuntimeError, match="audit"):
        run_eval(mode="fixture", backend=backend, trials=1, case_ids=["E03"], output_dir=tmp_path)
    assert not (tmp_path / "summary.json").exists()
