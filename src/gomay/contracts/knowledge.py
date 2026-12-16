import datetime

from pydantic import StrictBool

from .base import ChunkId, Contract, Sku, Text


class Fact(Contract):
    customer_id: Text
    key: Text
    value: Text
    source: Text
    date: datetime.date
    active: StrictBool


class Passage(Contract):
    chunk_id: ChunkId
    version: Text
    content: Text
    sku: Sku | None
