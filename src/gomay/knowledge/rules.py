"""Return rules that B freezes and C enforces.

The wording lives in `data/policies`. `tests/knowledge/test_rules.py` fails if the two drift apart,
so a policy change must touch the document, this file and the boundary tests of C together.
"""

import datetime as dt
from dataclasses import dataclass

POLICY_VERSION = "v1"


@dataclass(frozen=True)
class ReturnRules:
    window: dt.timedelta = dt.timedelta(days=7)
    needs_confirmed_defect: bool = True
    same_sku_only: bool = True
    refund_full_paid_amount: bool = True
    approver_role: str = "manager"
    version: str = POLICY_VERSION
    exchange_refs: tuple[str, ...] = ("doi-tra#1", "doi-tra#2", "doi-tra#3")
    refund_refs: tuple[str, ...] = ("doi-tra#1", "doi-tra#2", "hoan-tien#1")

    def within_window(self, delivered_at: dt.datetime | None, at: dt.datetime) -> bool:
        """Exactly 7 x 24 hours after delivery still counts. Undelivered orders never do."""
        return delivered_at is not None and dt.timedelta(0) <= at - delivered_at <= self.window


RETURN_RULES = ReturnRules()
