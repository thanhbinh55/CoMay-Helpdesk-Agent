"""Coordinate independent hosts using SQLite's process locks, released even on a crash."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path


@contextmanager
def exclusive(path: Path, *, timeout: float = 10) -> Iterator[None]:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=timeout)) as db:
        db.execute("BEGIN IMMEDIATE")
        yield
