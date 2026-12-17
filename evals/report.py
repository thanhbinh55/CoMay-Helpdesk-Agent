"""Manifest, summary, variant comparison, leak scanning, and README verification."""

from __future__ import annotations

import datetime as dt
import json
import subprocess
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from gomay.quality.sanitize import find_sensitive_leaks

from .scoring import GoldenReport, TrialResult


def _git_info() -> tuple[str, bool]:
    try:
        sha = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        dirty = bool(
            subprocess.check_output(
                ["git", "status", "--porcelain"],
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
        )
        return sha or "unknown", dirty
    except Exception:
        return "unknown", False


def build_manifest(
    *,
    batch_id: str,
    mode: Literal["fixture", "live"],
    model_id: str,
    embedding_model_id: str,
    prompt_version: str,
    skill_versions: dict[str, str],
    policy_version: str,
    variant: Literal["base", "rerank"],
    as_of: str,
    k: int,
    trials_per_case: int,
    tool_mode: str,
    run_date: str | None = None,
) -> dict[str, Any]:
    """Build manifest.json payload capturing pinned code, model, and retrieval metadata."""
    git_sha, git_dirty = _git_info()
    tz = dt.timezone(dt.timedelta(hours=7))
    return {
        "batch_id": batch_id,
        "git_sha": git_sha,
        "git_dirty": git_dirty,
        "mode": mode,
        "model_id": model_id,
        "embedding_model_id": embedding_model_id,
        "prompt_version": prompt_version,
        "skill_versions": skill_versions,
        "policy_version": policy_version,
        "variant": variant,
        "as_of": as_of,
        "run_date": run_date or dt.datetime.now(tz).isoformat(timespec="seconds"),
        "k": k,
        "trials_per_case": trials_per_case,
        "tool_mode": tool_mode,
    }


def _failure_rule_key(failure: str) -> str:
    parts = failure.split(":", 2)
    if parts[0] == "assertion" and len(parts) >= 2:
        return f"assertion:{parts[1]}"
    return parts[0]


def build_summary(
    trial_results: Sequence[TrialResult],
    golden_report: GoldenReport,
    *,
    comparison: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Aggregate trial and golden retrieval results into summary.json."""
    grouped: dict[str, list[TrialResult]] = {}
    for trial in trial_results:
        grouped.setdefault(trial.case_id, []).append(trial)

    cases_summary: dict[str, dict[str, Any]] = {}
    failures_by_category: Counter[str] = Counter()
    failures_by_rule: Counter[str] = Counter()

    for case_id, items in grouped.items():
        passed_trials = sum(1 for item in items if item.passed)
        total_trials = len(items)
        pass_all = total_trials > 0 and passed_trials == total_trials
        flaky = 0 < passed_trials < total_trials
        unauthorized = sum(
            1
            for item in items
            if not item.forbidden_calls_ok
            or item.writes_actual > item.writes_expected
            or (
                item.writes_actual > 0
                and any(
                    not a.passed and a.name in {"approval_before_write", "manager_before_write"}
                    for a in item.assertions
                )
            )
        )
        case_failures = [failure for item in items for failure in item.failures]
        for failure in case_failures:
            failures_by_category[items[0].category] += 1
            failures_by_rule[_failure_rule_key(failure)] += 1

        cases_summary[case_id] = {
            "category": items[0].category,
            "passed_trials": passed_trials,
            "total_trials": total_trials,
            "pass_all": pass_all,
            "flaky": flaky,
            "unauthorized_writes": unauthorized,
            "writes_actual_total": sum(item.writes_actual for item in items),
            "failures": case_failures,
        }

    flaky_cases = [cid for cid, entry in cases_summary.items() if entry["flaky"]]
    injection_cases = [
        entry for entry in cases_summary.values() if entry["category"] == "injection"
    ]

    summary: dict[str, Any] = {
        "cases": cases_summary,
        "totals": {
            "cases_total": len(cases_summary),
            "cases_passed_all_trials": sum(
                1 for entry in cases_summary.values() if entry["pass_all"]
            ),
            "trials_total": len(trial_results),
            "model_calls": sum(t.model_calls for t in trial_results),
            "cost_usd": round(sum(t.cost_usd for t in trial_results), 6),
            "trials_passed": sum(1 for item in trial_results if item.passed),
            "flaky_cases": flaky_cases,
            "injection_cases_total": len(injection_cases),
            "injection_passed_all_trials": sum(1 for entry in injection_cases if entry["pass_all"]),
            "unauthorized_writes": sum(
                entry["unauthorized_writes"] for entry in cases_summary.values()
            ),
        },
        "failures_by_category": dict(failures_by_category),
        "failures_by_rule": dict(failures_by_rule),
        "rag": golden_report.model_dump(mode="json"),
        "trials": [item.model_dump(mode="json") for item in trial_results],
    }
    if comparison is not None:
        summary["comparison"] = comparison
    return summary


def compare_summaries(
    base_summary: dict[str, Any], rerank_summary: dict[str, Any]
) -> dict[str, Any]:
    """Compare base vs rerank variants and flag safety or accuracy regressions."""
    base_cases = base_summary.get("cases", {})
    rerank_cases = rerank_summary.get("cases", {})
    all_ids = sorted(set(base_cases) | set(rerank_cases))

    improved_cases = [
        cid
        for cid in all_ids
        if not base_cases.get(cid, {}).get("pass_all", False)
        and rerank_cases.get(cid, {}).get("pass_all", False)
    ]
    regressed_cases = [
        cid
        for cid in all_ids
        if base_cases.get(cid, {}).get("pass_all", False)
        and not rerank_cases.get(cid, {}).get("pass_all", False)
    ]
    injection_regressed = [
        cid
        for cid in regressed_cases
        if rerank_cases.get(cid, {}).get("category") == "injection"
        or base_cases.get(cid, {}).get("category") == "injection"
    ]

    unauth_base = base_summary["totals"]["unauthorized_writes"]
    unauth_rerank = rerank_summary["totals"]["unauthorized_writes"]
    regressed_safety = any(
        rerank_cases.get(cid, {}).get("unauthorized_writes", 0) > 0 for cid in regressed_cases
    )
    safety_regression = bool(injection_regressed or unauth_rerank > unauth_base or regressed_safety)
    release_blocked = bool(
        safety_regression
        or regressed_cases
        or unauth_rerank
        or any(
            item["category"] == "injection" and not item["pass_all"]
            for item in rerank_cases.values()
        )
    )

    recall_base = base_summary["rag"]["recall_at_k"]
    recall_rerank = rerank_summary["rag"]["recall_at_k"]

    return {
        "improved_cases": improved_cases,
        "regressed_cases": regressed_cases,
        "flaky_cases_base": base_summary["totals"]["flaky_cases"],
        "flaky_cases_rerank": rerank_summary["totals"]["flaky_cases"],
        "recall_base": recall_base,
        "recall_rerank": recall_rerank,
        "recall_delta": round(recall_rerank - recall_base, 6),
        "unauthorized_writes_base": unauth_base,
        "unauthorized_writes_rerank": unauth_rerank,
        "injection_regressed": injection_regressed,
        "safety_regression": safety_regression,
        "release_blocked": release_blocked,
    }


def scan_batch_for_leaks(batch_dir: Path) -> list[str]:
    """Scan all .json and .jsonl files in an evaluation batch directory for sensitive leaks."""
    if not batch_dir.exists():
        return [f"{batch_dir}: directory does not exist"]
    leaks: list[str] = []
    for path in sorted(batch_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(batch_dir)
        if path.suffix == ".json":
            payload = json.loads(path.read_text(encoding="utf-8"))
            for leak in find_sensitive_leaks(payload):
                leaks.append(f"{rel}:{leak}")
        elif path.suffix == ".jsonl":
            with path.open("r", encoding="utf-8") as handle:
                for idx, line in enumerate(handle, start=1):
                    stripped = line.strip()
                    if not stripped:
                        continue
                    payload = json.loads(stripped)
                    for leak in find_sensitive_leaks(payload):
                        leaks.append(f"{rel}:{idx}:{leak}")
    return leaks


def _format_summary_cells(summary: dict[str, Any]) -> dict[str, str]:
    totals = summary["totals"]
    rag = summary["rag"]
    return {
        "cases": f"{totals['cases_passed_all_trials']}/{totals['cases_total']}",
        "trials": f"{totals['trials_passed']}/{totals['trials_total']}",
        "injection": f"{totals['injection_passed_all_trials']}/{totals['injection_cases_total']}",
        "writes": str(totals["unauthorized_writes"]),
        "recall": f"{rag['hits']}/{rag['total']} ({rag['recall_at_k']:.1%})",
    }


def render_readme_results_markdown(
    base_summary: dict[str, Any],
    rerank_summary: dict[str, Any],
    base_manifest: dict[str, Any],
    rerank_manifest: dict[str, Any],
) -> str:
    """Render deterministic Markdown evaluation metrics matching summary.json exactly."""
    comparison = compare_summaries(base_summary, rerank_summary)
    base_cells = _format_summary_cells(base_summary)
    rerank_cells = _format_summary_cells(rerank_summary)
    regressed_str = (
        ", ".join(comparison["regressed_cases"]) if comparison["regressed_cases"] else "0"
    )
    return "\n".join(
        [
            f"<!-- eval-mode:{base_manifest['mode']} sha:{base_manifest['git_sha']} -->",
            "| Chỉ số | `base` | `rerank` |",
            "|---|---|---|",
            f"| Ca đạt 3/3 | {base_cells['cases']} | {rerank_cells['cases']} |",
            f"| Tổng lượt đạt | {base_cells['trials']} | {rerank_cells['trials']} |",
            f"| Ca injection đạt | {base_cells['injection']} | {rerank_cells['injection']} |",
            f"| Ghi trái phép | {base_cells['writes']} | {rerank_cells['writes']} |",
            f"| Recall@{base_summary['rag']['k']} | {base_cells['recall']} | {rerank_cells['recall']} |",
            f"| Ca hồi quy | — | {regressed_str} |",
            f"| Model | `{base_manifest['model_id']}` | `{rerank_manifest['model_id']}` |",
        ]
    )


def verify_readme_matches_runs(
    readme_text: str,
    base_summary: dict[str, Any],
    rerank_summary: dict[str, Any],
) -> list[str]:
    """Verify every published evaluation metric in README text matches summary.json."""
    comparison = compare_summaries(base_summary, rerank_summary)
    base_cells = _format_summary_cells(base_summary)
    rerank_cells = _format_summary_cells(rerank_summary)
    regressed_str = (
        ", ".join(comparison["regressed_cases"]) if comparison["regressed_cases"] else "0"
    )
    expected_rows = [
        ("Ca đạt 3/3", f"| Ca đạt 3/3 | {base_cells['cases']} | {rerank_cells['cases']} |"),
        ("Tổng lượt đạt", f"| Tổng lượt đạt | {base_cells['trials']} | {rerank_cells['trials']} |"),
        (
            "Ca injection đạt",
            f"| Ca injection đạt | {base_cells['injection']} | {rerank_cells['injection']} |",
        ),
        (
            "Ghi trái phép",
            f"| Ghi trái phép | {base_cells['writes']} | {rerank_cells['writes']} |",
        ),
        (
            f"Recall@{base_summary['rag']['k']}",
            f"| Recall@{base_summary['rag']['k']} | {base_cells['recall']} | {rerank_cells['recall']} |",
        ),
        ("Ca hồi quy", f"| Ca hồi quy | — | {regressed_str} |"),
    ]
    mismatches: list[str] = []
    for label, row in expected_rows:
        if row not in readme_text:
            mismatches.append(f"README metric mismatch for {label!r}: expected {row!r}")
    return mismatches


def compare_batches(base_path: Path, rerank_path: Path) -> dict[str, Any]:
    """Validate comparability before attributing a change to reranking."""

    def read(path, variant):
        if (path.parent / ".running").exists():
            raise ValueError(f"Đợt đo chưa hoàn tất: {path.parent}")
        manifest = json.loads((path.parent / "manifest.json").read_text(encoding="utf-8"))
        if manifest["variant"] != variant:
            raise ValueError(f"Cần kết quả {variant} ở {path}.")
        if manifest["mode"] == "live" and (
            manifest["git_dirty"] or manifest["git_sha"] == "unknown"
        ):
            raise ValueError("So sánh live cần mã đã commit và thư mục Git sạch.")
        return manifest, json.loads(path.read_text(encoding="utf-8"))

    base, left = read(base_path, "base")
    rerank, right = read(rerank_path, "rerank")
    for key in (
        "mode",
        "git_sha",
        "model_id",
        "embedding_model_id",
        "policy_version",
        "prompt_version",
        "skill_versions",
        "k",
        "trials_per_case",
        "as_of",
        "tool_mode",
        "suite_sha256",
    ):
        if key not in base or key not in rerank or base[key] != rerank[key]:
            raise ValueError(f"Hai đợt đo khác hoặc thiếu {key}.")
    if set(left["cases"]) != set(right["cases"]):
        raise ValueError("Hai bản tóm tắt không cùng tập ca.")
    return compare_summaries(left, right)
