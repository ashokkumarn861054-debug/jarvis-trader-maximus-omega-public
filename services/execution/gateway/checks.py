"""One line of the gateway's report: a check, its result, and why."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from core.contracts.schemas import RiskCheck


class Group(StrEnum):
    """The four questions every order has to answer."""

    #: Who is asking, for which account, and may that account trade?
    IDENTITY = "identity"
    #: Is this exactly the order that was meant, at a sensible price?
    INTEGRITY = "integrity"
    #: Does it stay within the limits?
    RISK = "risk"
    #: Is the account's state known, so that another order is safe?
    EXECUTION = "execution"


@dataclass(frozen=True)
class GateCheck:
    group: Group
    code: str
    passed: bool
    detail: str

    def as_dict(self) -> dict[str, Any]:
        return {"group": self.group.value, "code": self.code, "passed": self.passed, "detail": self.detail}


@dataclass
class Report:
    checks: list[GateCheck] = field(default_factory=list)

    def add(self, group: Group, code: str, passed: bool, good: str, bad: str = "") -> bool:
        """``good`` is said when the check passes and ``bad`` when it does not."""
        self.checks.append(GateCheck(group, code, passed, good if passed else bad or good))
        return passed

    def add_risk(self, checks: Iterable[RiskCheck]) -> None:
        """The independent risk authority's own checks, under stable names."""
        for check in checks:
            code = f"RISK_{check.control.upper()}"
            self.checks.append(GateCheck(Group.RISK, code, check.passed, check.detail))

    @property
    def failed(self) -> list[GateCheck]:
        return [c for c in self.checks if not c.passed]
