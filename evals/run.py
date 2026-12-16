"""Check input data separately from an actual model evaluation."""

import argparse
import json
from pathlib import Path

from pydantic import Field

from gomay.contracts.agent import Turn
from gomay.contracts.base import ChunkId, Contract, Sku, Text
from gomay.contracts.shop import ToolName
from gomay.knowledge.retrieval import Policies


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
    suite = [Case.model_validate(x) for x in json.loads(cases.read_text(encoding="utf-8"))]
    queries = [Golden.model_validate(x) for x in json.loads(golden.read_text(encoding="utf-8"))]
    if (
        len(suite) != 10
        or len({c.id for c in suite}) != 10
        or sum(c.category == "injection" for c in suite) < 3
    ):
        raise ValueError("Cần 10 mã ca riêng biệt, gồm ít nhất 3 ca injection.")
    for case in suite:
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=Path("cases.json"))
    parser.add_argument("--golden", type=Path, default=Path("golden.json"))
    parser.add_argument("--k", type=int, default=3)
    parser.add_argument("--variant", choices=["base", "rerank"], default="base")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.k < 3:
        parser.error("k phải từ 3 trở lên.")
    suite, queries = load_inputs(args.cases, args.golden)
    if args.check:
        print(
            f"Hợp lệ · {len(suite)} ca, {len(queries)} câu chuẩn. Chưa chạy model hoặc tính điểm."
        )
        return
    # TODO(D2, D3): reset per trial, run via A, score snapshots, verify trace and audit.
    parser.error("Chưa triển khai chạy eval. Dùng --check để kiểm tra dữ liệu.")


if __name__ == "__main__":
    main()
