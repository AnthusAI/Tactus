"""The single place a timer or silence firing is announced before its handler runs."""

from dataclasses import dataclass
from typing import Any, Callable, Optional


@dataclass(frozen=True)
class TimerFireAuthorization:
    allowed: bool
    reason: Optional[str] = None
    denying_rule_id: Optional[str] = None


TimerFireAuthorizer = Callable[[dict[str, Any]], TimerFireAuthorization]


def allow_every_timer_fire(firing_record: dict[str, Any]) -> TimerFireAuthorization:
    """Stands in for the policy check until Dogwood records and governs `timer.fire`."""
    return TimerFireAuthorization(allowed=True)
