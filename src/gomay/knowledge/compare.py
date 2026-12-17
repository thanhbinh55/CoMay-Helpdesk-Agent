"""Put two retrieval runs side by side, question by question (B4).

Reads the `rag` part of the `summary.json` files that module D writes for `base` and `rerank`.
"""

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Change:
    id: str
    query: str
    expected: str
    before: int  # Position of the expected passage, 0 when it is missing.
    after: int
    wrong_sku: tuple[str, ...]

    @property
    def verdict(self) -> str:
        if self.wrong_sku:
            return "sai SKU"
        if self.before and not self.after:
            return "mất nguồn"
        if self.after and not self.before:
            return "thêm nguồn"
        if self.before == self.after:
            return "giữ nguyên" if self.after else "vẫn thiếu"
        return "lên hạng" if self.after < self.before else "xuống hạng"


def load_rag(path: Path) -> dict[str, dict]:
    """Accepts a summary file or the folder of one eval batch."""
    file = path / "summary.json" if path.is_dir() else path
    rows = json.loads(file.read_text(encoding="utf-8"))["rag"]["per_query"]
    return {row["id"]: row for row in rows}


def _position(row: dict) -> int:
    found = row["retrieved_chunk_ids"]
    return found.index(row["expected_chunk_id"]) + 1 if row["expected_chunk_id"] in found else 0


def compare(base: dict[str, dict], rerank: dict[str, dict]) -> list[Change]:
    if base.keys() != rerank.keys():
        raise ValueError("Hai bản đo không cùng bộ câu hỏi.")
    changes = []
    for key, before in base.items():
        after = rerank[key]
        if (before["query"], before["expected_chunk_id"]) != (
            after["query"],
            after["expected_chunk_id"],
        ):
            raise ValueError(f"{key} khác nội dung giữa hai bản đo.")
        changes.append(
            Change(
                id=key,
                query=before["query"],
                expected=before["expected_chunk_id"],
                before=_position(before),
                after=_position(after),
                wrong_sku=tuple(after["sku_mismatches"]),
            )
        )
    return changes


def render(changes: list[Change]) -> str:
    """A Markdown table for the report, worst news first."""
    order = [
        "sai SKU",
        "mất nguồn",
        "xuống hạng",
        "vẫn thiếu",
        "thêm nguồn",
        "lên hạng",
        "giữ nguyên",
    ]
    rows = sorted(changes, key=lambda c: (order.index(c.verdict), c.id))
    total = len(changes)
    lines = [
        f"Recall@3 · base {sum(c.before > 0 for c in changes)}/{total} · rerank {sum(c.after > 0 for c in changes)}/{total}",
        "",
        "| Câu | Nguồn đích | Hạng base | Hạng rerank | Nhận xét |",
        "|---|---|---|---|---|",
    ]
    lines += [
        f"| {c.id} · {c.query} | `{c.expected}` | {c.before or 'không có'} | {c.after or 'không có'} | "
        f"{c.verdict}{': ' + ', '.join(c.wrong_sku) if c.wrong_sku else ''} |"
        for c in rows
    ]
    return "\n".join(lines)
