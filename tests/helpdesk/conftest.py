"""Build the real local policy index once. Every app still gets a fresh shop, log and desk."""

from functools import cache

import pytest

from gomay.helpdesk import app
from gomay.knowledge.retrieval import Policies


@cache
def _offline_index():
    return Policies()


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.delenv("EMBEDDING_MODEL_ID", raising=False)

    def policies(*, variant, reranker):
        copy = _offline_index().with_variant(variant)
        copy.reranker = reranker
        return copy

    monkeypatch.setattr(app, "Policies", policies)
