import json

import pytest

from gomay.knowledge.compare import compare, load_rag, render


def summary(tmp_path, name, rows):
    folder = tmp_path / name
    folder.mkdir()
    per_query = [
        {
            "id": key,
            "query": f"câu {key}",
            "sku": None,
            "expected_chunk_id": "doi-tra#1",
            "retrieved_chunk_ids": found,
            "hit": "doi-tra#1" in found,
            "sku_mismatches": wrong,
        }
        for key, found, wrong in rows
    ]
    (folder / "summary.json").write_text(json.dumps({"rag": {"per_query": per_query}}))
    return folder


def test_reports_lost_sources_and_wrong_models_first(tmp_path):
    one, two, none = ["doi-tra#1", "x#1"], ["x#1", "doi-tra#1"], ["x#1"]
    base = summary(
        tmp_path,
        "base",
        [("G1", one, []), ("G2", one, []), ("G3", none, []), ("G4", two, []), ("G5", one, [])],
    )
    rerank = summary(
        tmp_path,
        "rerank",
        [
            ("G1", one, []),
            ("G2", none, []),
            ("G3", two, []),
            ("G4", one, []),
            ("G5", one, ["faq#1"]),
        ],
    )
    changes = compare(load_rag(base), load_rag(rerank / "summary.json"))
    assert {c.id: c.verdict for c in changes} == {
        "G1": "giữ nguyên",
        "G2": "mất nguồn",
        "G3": "thêm nguồn",
        "G4": "lên hạng",
        "G5": "sai SKU",
    }
    table = render(changes)
    assert table.startswith("Recall@3 · base 4/5 · rerank 4/5")
    assert table.index("G5") < table.index("G2") < table.index("G1")


def test_different_question_sets_are_refused(tmp_path):
    base = summary(tmp_path, "base", [("G1", [], [])])
    other = summary(tmp_path, "rerank", [("G2", [], [])])
    with pytest.raises(ValueError):
        compare(load_rag(base), load_rag(other))
