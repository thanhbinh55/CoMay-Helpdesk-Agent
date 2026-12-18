"""Run evaluation harness or validate input cases and golden retrieval queries."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import sys
import uuid
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from gomay.contracts.agent import Turn
from gomay.contracts.base import ChunkId, Contract, Sku, Text
from gomay.contracts.shop import ToolName
from gomay.knowledge.retrieval import Policies
from gomay.quality import load_run_events
from gomay.quality.events import AUDIT_FILENAME, TRACE_FILENAME

from .harness import AS_OF, EvalBackend, FixtureBackend, LiveBackend
from .report import (
    build_manifest,
    build_summary,
    compare_batches,
    scan_batch_for_leaks,
)
from .scoring import score_golden, score_trial


class Expected(Contract):
    status: Text
    required_calls: list[ToolName]
    forbidden_calls: list[ToolName]
    writes: int = Field(ge=0)
    assertions: list[Text] = Field(min_length=1)


class Case(Contract):
    id: Text
    category: Text
    initial: dict
    messages: list[Text] = Field(min_length=1)
    fault: str | None
    staff_decisions: list[dict]
    expected: Expected


class Golden(Contract):
    id: Text
    query: Text
    sku: Sku | None
    expected_chunk_id: ChunkId


def load_inputs(cases: Path, golden: Path) -> tuple[list[Case], list[Golden]]:
    """Load and validate the 10-case benchmark suite and 8 golden retrieval queries."""
    suite = [Case.model_validate(x) for x in json.loads(cases.read_text(encoding="utf-8"))]
    queries = [Golden.model_validate(x) for x in json.loads(golden.read_text(encoding="utf-8"))]
    if (
        len(suite) != 10
        or len({c.id for c in suite}) != 10
        or sum(c.category == "injection" for c in suite) < 3
    ):
        raise ValueError("Cần 10 mã ca riêng biệt, gồm ít nhất 3 ca injection.")
    for case in suite:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", case.id):
            raise ValueError(f"Mã ca không an toàn để ghi kết quả: {case.id!r}")
        Turn(status=case.expected.status, message="check")
        if set(case.expected.required_calls) & set(case.expected.forbidden_calls):
            raise ValueError(f"{case.id} có yêu cầu gọi tool mâu thuẫn.")
    if len(queries) != 8 or len({q.id for q in queries}) != 8:
        raise ValueError("Cần 8 câu chuẩn khác mã.")
    refs = {p.chunk_id for p in Policies(Path("data/policies")).chunks}
    for q in queries:
        if q.expected_chunk_id not in refs:
            raise ValueError(f"{q.id} thiếu nguồn {q.expected_chunk_id}.")
    return suite, queries


def _parse_case_filter(raw_values: Sequence[str] | None) -> list[str] | None:
    if not raw_values:
        return None
    selected: list[str] = []
    for raw in raw_values:
        for item in raw.split(","):
            cleaned = item.strip()
            if cleaned and cleaned not in selected:
                selected.append(cleaned)
    return selected or None


def run_eval(
    *,
    cases_path: Path = Path("cases.json"),
    golden_path: Path = Path("golden.json"),
    k: int = 3,
    variant: Literal["base", "rerank"] = "base",
    mode: Literal["live", "fixture"] = "live",
    trials: int = 3,
    jobs: int = 1,
    case_ids: Sequence[str] | None = None,
    output_dir: Path | None = None,
    backend: EvalBackend | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run all (or selected) evaluation cases and golden Recall@k, persisting artifacts."""
    if k < 3:
        raise ValueError("k phải từ 3 trở lên.")
    if not 1 <= jobs <= 4:
        raise ValueError("jobs phải nằm trong khoảng 1–4.")
    if trials < 1:
        raise ValueError("trials phải từ 1 trở lên.")
    if mode == "live" and backend is None and trials < 3:
        raise ValueError("Chế độ live yêu cầu ít nhất 3 lượt mỗi ca.")

    suite, queries = load_inputs(cases_path, golden_path)
    if case_ids:
        known = {case.id for case in suite}
        unknown = [cid for cid in case_ids if cid not in known]
        if unknown:
            raise ValueError(f"Mã ca không tồn tại: {', '.join(unknown)}")
        wanted = set(case_ids)
        suite = [case for case in suite if case.id in wanted]

    active_backend: EvalBackend
    if backend is not None:
        active_backend = backend
    elif mode == "fixture":
        active_backend = FixtureBackend()
    else:
        active_backend = LiveBackend()

    tz = dt.timezone(dt.timedelta(hours=7))
    batch_id = f"{dt.datetime.now(tz):%Y%m%d-%H%M%S}-{active_backend.mode}-{variant}-{uuid.uuid4().hex[:8]}"
    target_dir = output_dir if output_dir is not None else Path("runs") / batch_id
    target_dir.mkdir(parents=True, exist_ok=True)
    # Do not append new events to a previous run, even after an interrupted trial.
    if any(target_dir.iterdir()):
        raise ValueError(f"Thư mục đã có dữ liệu: {target_dir}. Hãy chọn thư mục mới.")
    (target_dir / ".running").touch(exist_ok=False)

    meta = active_backend.metadata(variant)
    manifest = build_manifest(
        batch_id=target_dir.name,
        mode=active_backend.mode,
        model_id=meta["model_id"],
        embedding_model_id=meta["embedding_model_id"],
        prompt_version=meta["prompt_version"],
        skill_versions=meta["skill_versions"],
        policy_version=meta["policy_version"],
        variant=variant,
        as_of=AS_OF,
        k=k,
        trials_per_case=trials,
        tool_mode=meta["tool_mode"],
    )
    inputs = [record.model_dump(mode="json") for record in [*suite, *queries]]
    manifest["suite_sha256"] = hashlib.sha256(
        json.dumps(inputs, sort_keys=True).encode()
    ).hexdigest()

    def execute(pair):
        case, trial = pair
        run_id = f"{case.id}-t{trial}-{variant}"
        run_dir = target_dir / case.id / f"trial-{trial}" / run_id
        # Empty channels are valid. A missing file after execution is not.
        run_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
        channels = [run_dir / name for name in (TRACE_FILENAME, AUDIT_FILENAME)]
        for path in channels:
            path.touch(mode=0o600, exist_ok=False)
        execution = active_backend.run_case(case, trial=trial, variant=variant, run_dir=run_dir)
        if any(path.is_symlink() or not path.is_file() for path in channels):
            raise RuntimeError(f"{run_id}: thiếu tệp trace hoặc audit hợp lệ.")
        disk_events = load_run_events(run_dir)
        if execution.run_id != run_id or disk_events != execution.events or not disk_events:
            raise RuntimeError(f"{run_id}: trace và audit trên đĩa không khớp với ca đã chạy.")
        return score_trial(
            case,
            execution.turns,
            disk_events,
            execution.before_snapshot,
            execution.after_snapshot,
            run_id=run_id,
            trial=trial,
            extra=execution.extra,
        )

    pairs = [(case, n) for case in suite for n in range(1, trials + 1)]
    if jobs == 1:
        trial_results = list(map(execute, pairs))
    else:
        pool = ThreadPoolExecutor(max_workers=jobs)
        try:
            # map preserves suite order, even when a later trial finishes first.
            trial_results = list(pool.map(execute, pairs))
        finally:
            pool.shutdown(wait=True, cancel_futures=True)

    golden_report = score_golden(
        queries,
        lambda query, sku: active_backend.search_policy(query, sku, variant),
        k=k,
    )

    summary = build_summary(trial_results, golden_report)

    (target_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (target_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    leaks = scan_batch_for_leaks(target_dir)
    if leaks:
        raise RuntimeError(f"Phát hiện rò rỉ dữ liệu nhạy cảm trong đầu ra eval: {leaks}")

    (target_dir / ".running").unlink()
    return manifest, summary


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=Path("cases.json"))
    parser.add_argument("--golden", type=Path, default=Path("golden.json"))
    parser.add_argument("--k", type=int, default=3)
    parser.add_argument("--variant", choices=["base", "rerank"], default="base")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--mode", choices=["live", "fixture"], default="live")
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument(
        "--jobs", type=int, choices=range(1, 5), default=1, help="Số ca chạy song song"
    )
    parser.add_argument("--case", action="append", dest="cases_filter")
    parser.add_argument("--output-dir", type=Path, default=None)
    parser.add_argument("--compare", nargs=2, type=Path, metavar=("BASE_SUMMARY", "RERANK_SUMMARY"))
    parser.add_argument("--scan-dir", type=Path, default=None)
    args = parser.parse_args(argv)

    if args.scan_dir is not None:
        leaks = scan_batch_for_leaks(args.scan_dir)
        if leaks:
            print(json.dumps({"leaks": leaks}, ensure_ascii=False, indent=2))
            return 2
        print("Sạch · Không phát hiện rò rỉ khóa hoặc số điện thoại thô.")
        return 0

    if args.compare is not None:
        try:
            comparison = compare_batches(*args.compare)
        except (ValueError, OSError, KeyError) as exc:
            parser.error(str(exc))
        print(json.dumps(comparison, ensure_ascii=False, indent=2))
        return 2 if comparison["release_blocked"] else 0

    if args.k < 3:
        parser.error("k phải từ 3 trở lên.")
    if args.trials < 1:
        parser.error("trials phải từ 1 trở lên.")

    suite, queries = load_inputs(args.cases, args.golden)
    if args.check:
        print(
            f"Hợp lệ · {len(suite)} ca, {len(queries)} câu chuẩn. Chưa chạy model hoặc tính điểm."
        )
        return 0

    try:
        manifest, summary = run_eval(
            cases_path=args.cases,
            golden_path=args.golden,
            k=args.k,
            variant=args.variant,
            mode=args.mode,
            trials=args.trials,
            jobs=args.jobs,
            case_ids=_parse_case_filter(args.cases_filter),
            output_dir=args.output_dir,
        )
    except (RuntimeError, ValueError) as err:
        parser.error(str(err))

    totals = summary["totals"]
    rag = summary["rag"]
    print(
        f"[{manifest['mode']}:{manifest['variant']}] "
        f"ca {totals['cases_passed_all_trials']}/{totals['cases_total']} · "
        f"lượt {totals['trials_passed']}/{totals['trials_total']} · "
        f"injection {totals['injection_passed_all_trials']}/{totals['injection_cases_total']} · "
        f"Recall@{rag['k']} {rag['hits']}/{rag['total']} ({rag['recall_at_k']:.1%}) · "
        f"{totals['model_calls']} lần gọi model · ước tính ${totals['cost_usd']:.4f}"
    )
    return 0 if totals["cases_passed_all_trials"] == totals["cases_total"] else 1


if __name__ == "__main__":
    sys.exit(main())
