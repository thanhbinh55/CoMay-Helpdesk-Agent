from typing import Literal

from pydantic import AwareDatetime, Field, PositiveInt

from .base import ChunkId, Contract, Text


class Claim(Contract):
    claim: Text
    refs: list[ChunkId] = Field(min_length=1)


class Draft(Contract):
    message: Text
    claims: list[Claim]
    call_ids: list[Text]


class Failure(Contract):
    rule: Text
    expected: Text
    seen: Text


class Verdict(Contract):
    decision: Literal["pass", "revise", "handoff"]
    failures: list[Failure]


class Event(Contract):
    run_id: Text
    seq: PositiveInt
    at: AwareDatetime
    channel: Literal["trace", "audit"]
    event: Text
    call_id: Text | None
    request_id: Text | None
    actor_id: Text
    details: dict
