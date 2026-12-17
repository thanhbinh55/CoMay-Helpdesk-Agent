import json
from pathlib import Path

import pytest

from gomay.knowledge.embedding import ConceptVectors
from gomay.knowledge.rerank import model_reranker
from gomay.knowledge.retrieval import Policies

DOCS = Path("data/policies")


@pytest.fixture(scope="module")
def policies():
    return Policies(DOCS, embedders=[ConceptVectors()])


def questions():
    for name in ("dev", "qwen"):
        rows = json.loads(
            Path(f"tests/knowledge/retrieval_{name}.json").read_text(encoding="utf-8")
        )
        yield from rows


def ranks(policies):
    """Position of the first accepted passage, or 0 when it is missing."""
    for row in questions():
        if row["expected"]:
            found = [p.chunk_id for p in policies.search_policy(row["query"], row["sku"])]
            yield next((i for i, ref in enumerate(found, 1) if ref in row["expected"]), 0)


def test_rerank_lifts_the_right_passage(policies):
    base, ranked = list(ranks(policies)), list(ranks(policies.with_variant("rerank")))
    assert sum(map(bool, ranked)) >= sum(map(bool, base)) + 2
    assert ranked.count(1) >= base.count(1) + 5


def test_rerank_keeps_the_candidate_set(policies):
    for row in questions():
        found = policies.candidates(row["query"], row["sku"])
        ranked = policies.reranker(row["query"], row["sku"], found)
        assert sorted(c.passage.chunk_id for c in ranked) == sorted(
            c.passage.chunk_id for c in found
        )


@pytest.mark.parametrize(
    "question,sku,first",
    [
        ("Chỉ phím A bị gõ đúp", "KB75", "faq#2"),
        ("Phím nào trên bàn phím cũng bị gõ đúp", "KB75", "faq#4"),
        ("Đã thổi bụi rồi mà phím đó vẫn gõ đúp", "KB75", "faq#3"),
        ("Thời hạn đổi hàng là bao lâu?", None, "doi-tra#1"),
    ],
)
def test_step_fits_what_the_customer_reported(question, sku, first, policies):
    assert policies.with_variant("rerank").search_policy(question, sku)[0].chunk_id == first


class TestModelReranker:
    QUESTION = ("đổi hàng trong bao lâu", None)

    def run(self, reply):
        def call(purpose, payload):
            assert purpose == "rerank" and payload["data"]["question"] == self.QUESTION[0]
            if isinstance(reply, Exception):
                raise reply
            return reply

        policies = Policies(
            DOCS, variant="rerank", embedders=[ConceptVectors()], reranker=model_reranker(call)
        )
        return [p.chunk_id for p in policies.search_policy(*self.QUESTION)]

    def test_uses_the_model_order(self):
        assert self.run({"order": ["doi-tra#4"]})[0] == "doi-tra#4"

    @pytest.mark.parametrize(
        "reply",
        [
            {"order": ["bia-ra#1"]},
            {"order": "doi-tra#4"},
            {"order": ["doi-tra#4"], "note": "x"},
            {},
            RuntimeError("down"),
        ],
    )
    def test_falls_back_when_the_reply_is_unusable(self, reply, policies):
        plain = policies.with_variant("rerank").search_policy(*self.QUESTION)
        assert self.run(reply) == [p.chunk_id for p in plain]
