import threading
import time

import pytest

from gomay.harness.abort import Aborted, AbortSignal
from gomay.models.base import ModelError
from gomay.models.limiter import RateLimited
from gomay.models.scripted import ScriptedModel, say


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


class Skip(AbortSignal):
    """Moves the clock instead of sleeping."""

    def __init__(self, clock):
        super().__init__()
        self.clock, self.waits = clock, []

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.clock.now += seconds


def limited(per_minute, clock=time.monotonic):
    return RateLimited(ScriptedModel([say("ok")], repeat_last=True), per_minute, clock=clock)


def test_waits_only_when_the_minute_is_full():
    clock = Clock()
    signal, model = Skip(clock), limited(3, clock)
    for second in (0, 10, 20, 30):
        clock.now = max(clock.now, second)
        model.complete("s", [], signal=signal)
    assert signal.waits == [30]
    clock.now += 60
    model.complete("s", [], signal=signal)
    assert len(signal.waits) == 1


def test_gives_up_when_the_turn_would_end_first():
    clock = Clock()
    model = limited(1, clock)
    model.complete("s", [], signal=Skip(clock))
    with pytest.raises(ModelError) as error:
        model.complete("s", [], deadline=10.0, signal=Skip(clock))
    assert error.value.kind == "rate_limit"


def test_waiting_can_be_aborted():
    model, signal = limited(1), AbortSignal()
    model.complete("s", [])
    threading.Timer(0.05, signal.abort).start()
    with pytest.raises(Aborted):
        model.complete("s", [], signal=signal)


def test_threads_share_one_allowance():
    model = limited(5)
    results = []

    def one():
        try:
            model.complete("s", [], deadline=time.monotonic() + 1)
            results.append("ok")
        except ModelError:
            results.append("full")

    threads = [threading.Thread(target=one) for _ in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count("ok") == 5
