"""Who may run which tool, and how a person says yes.

Rules come from opencode's permission table and Codex exec policy: the last matching rule wins, and
anything unmatched falls back to the tool's own side-effect level. Approval follows DeepSeek Harness
`interaction/user-approval`: every path without a clear yes is a no.

An approver may answer now, or defer. A deferred request ends the turn and lives in the log, so staff can
answer hours later in another process and the same thread continues (`AgentLoop.resume`).
"""

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import Enum, IntEnum
from fnmatch import fnmatchcase
from typing import Any

log = logging.getLogger(__name__)


class SideEffect(IntEnum):
    READ_LOCAL = 0
    READ_NETWORK = 1
    WRITE_REVERSIBLE = 2
    WRITE_FINAL = 3

    @property
    def writes(self) -> bool:
        return self >= SideEffect.WRITE_REVERSIBLE


class Access(str, Enum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


@dataclass(frozen=True)
class Rule:
    """`tool` is a glob such as `get_*`. A rule that allows a write must name the tool exactly."""

    tool: str
    access: Access


@dataclass(frozen=True)
class Permissions:
    rules: Sequence[Rule] = ()

    def __post_init__(self) -> None:
        for rule in self.rules:
            if rule.access is Access.ALLOW and rule.tool == "*":
                raise ValueError("A wildcard may not allow every tool.")

    def check(self, tool: str, side_effect: SideEffect) -> Access:
        default = Access.ASK if side_effect.writes else Access.ALLOW
        for rule in reversed(self.rules):
            if not fnmatchcase(tool, rule.tool):
                continue
            if rule.access is Access.ALLOW and side_effect.writes and rule.tool != tool:
                continue  # A glob meant for reads must not unlock a write that happens to match.
            return rule.access
        return default


class Outcome(str, Enum):
    ALLOWED = "allowed"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    UNAVAILABLE = "unavailable"
    DEFERRED = "deferred"


DENIAL_HINTS = {
    Outcome.REJECTED: "Người duyệt đã từ chối. Không gọi lại. Báo khách là yêu cầu không được chấp nhận.",
    Outcome.CANCELLED: "Yêu cầu đã bị hủy. Không gọi lại.",
    Outcome.UNAVAILABLE: "Hiện không có người duyệt. Không gọi lại. Báo khách là yêu cầu chưa thực hiện.",
}


@dataclass(frozen=True)
class ApprovalRequest:
    """Everything a person needs to judge the write. `arguments` are final: approval covers only them."""

    request_id: str
    tool: str
    side_effect: int
    arguments: dict[str, Any]
    summary: str = ""
    details: dict[str, Any] = field(default_factory=dict)


Approver = Callable[[ApprovalRequest], Outcome]


def defer(request: ApprovalRequest) -> Outcome:
    """Approver for customer-facing channels: park the request for staff."""
    return Outcome.DEFERRED


def decide(approver: Approver | None, request: ApprovalRequest) -> Outcome:
    if approver is None:
        return Outcome.UNAVAILABLE
    try:
        return Outcome(approver(request))
    except KeyboardInterrupt:
        return Outcome.CANCELLED
    except Exception:
        log.exception("Approval channel failed")
        return Outcome.UNAVAILABLE
