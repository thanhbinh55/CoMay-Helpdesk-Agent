from pathlib import Path

from gomay.knowledge.retrieval import Policies


def test_policy_refs_are_unique():
    policies = Policies(Path("data/policies"))
    ids = [p.chunk_id for p in policies.chunks]
    assert len(ids) == len(set(ids))
    assert {"doi-tra#1", "doi-tra#2", "doi-tra#3", "hoan-tien#1"} <= set(ids)


def test_top_three_and_no_order_data():
    policies = Policies(Path("data/policies"))
    result = policies.search_policy("yêu cầu được gửi trong 7 ngày", "KB68")
    assert 1 <= len(result) <= 3
    assert result[0].chunk_id == "doi-tra#1"
    assert policies.search_policy("GM1024", None) == []


def test_x03_other_sku_is_excluded():
    policies = Policies(Path("data/policies"))
    result = policies.search_policy("KB75 gõ hai ký tự", "KB68")
    assert all(p.chunk_id != "faq#1" for p in result)
