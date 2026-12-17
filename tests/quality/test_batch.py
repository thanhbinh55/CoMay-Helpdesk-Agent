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
