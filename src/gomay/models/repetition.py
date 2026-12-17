"""Catch a model that writes the same passage over and over, before it burns the whole output limit.

Shortened from Hermes `repetition_guard.py` with the same thresholds: an exact block, back to back, at least
five times, covering at least half of the text under review.
"""

MIN_LENGTH = 400
MIN_REPEATS = 5
WINDOW = 2000  # Only the tail, so the cost does not grow with the answer.


def is_runaway(text: str) -> bool:
    tail = text[-WINDOW:]
    if len(tail) < MIN_LENGTH:
        return False
    for period in range(1, len(tail) // MIN_REPEATS + 1):
        run = 0  # Trailing characters equal to themselves shifted by `period`.
        while run < len(tail) - period and tail[-1 - run] == tail[-1 - run - period]:
            run += 1
        covered = run + period
        if covered >= period * MIN_REPEATS and covered >= len(tail) / 2:
            return True
    return False
