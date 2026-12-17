import json
import sqlite3
from pathlib import Path

import pytest

from gomay.helpdesk.shop import ShopStore


def test_seed_and_restart(tmp_path):
    path = tmp_path / "shop.db"
    store = ShopStore(path)
    snapshot = store.snapshot()
    assert set(snapshot) == {"orders", "inventory", "tickets", "operations"}
    assert len(snapshot["orders"]) == 24
    assert len(snapshot["inventory"]) == 12
    demo = json.loads(Path("data/shop/demo.json").read_text(encoding="utf-8"))
    assert snapshot["orders"][:3] == demo["orders"]
    assert demo["inventory"].items() <= snapshot["inventory"].items()
    assert not snapshot["operations"] and not snapshot["tickets"]
    store.reset_fixture("X02", "empty")
    assert ShopStore(path).snapshot()["inventory"]["KB68"] == 0
    store.reset_fixture("E01", None)
    assert store.snapshot() == snapshot


def test_transaction_rollback():
    store = ShopStore(":memory:")
    before = store.snapshot()
    with pytest.raises(sqlite3.IntegrityError), store.transaction(write=True) as db:
        db.execute("UPDATE orders SET version=version+1")
        db.execute("UPDATE inventory SET available=-1")
    assert store.snapshot() == before
