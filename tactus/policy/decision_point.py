"""
The Tactus-owned contract every policy call site uses.

A call site describes an action as a PolicyEvent. Before the action it asks
for a decision with request(); after the action it reports the result with
record_outcome(), so rules that look back in time can see it. restore()
rebuilds the evaluator's history from recorded events, for resumed runs.
Call sites never import an evaluator directly, so the evaluator can change
without touching them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Protocol, Sequence

from tactus.policy.vocabulary import AUTHOR_POLICY_LAYER, TOOL_ACTION_GROUP


@dataclass(frozen=True)
class PolicyEvent:
    kind: str
    action_name: str
    agent_name: str
    action_group: str = TOOL_ACTION_GROUP
    input_arguments: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    action_name: str
    layer: str = AUTHOR_POLICY_LAYER
    deciding_rule_identifiers: tuple[str, ...] = ()
    reason: str = ""

    @property
    def verdict(self) -> str:
        return "allow" if self.allowed else "deny"

    @property
    def explanation(self) -> str:
        if self.deciding_rule_identifiers:
            return ", ".join(self.deciding_rule_identifiers)
        return self.reason

    def denial_message(self) -> str:
        return f"Denied by policy ({self.layer}: {self.explanation})"


@dataclass(frozen=True)
class RecordedPolicyEvent:
    event: PolicyEvent
    timestamp: int
    recorded_verdict: Optional[str] = None


class PolicyDecisionPoint(Protocol):
    def governs_action(self, action_group: str, action_name: str) -> bool: ...

    def request(self, policy_event: PolicyEvent) -> PolicyDecision: ...

    def record_outcome(self, policy_event: PolicyEvent) -> None: ...

    def restore(self, recorded_events: Sequence[RecordedPolicyEvent]) -> list[str]: ...


class PolicyConfigurationError(Exception):
    def __init__(self, diagnostic_messages: Sequence[str], *, source_label: str = ""):
        self.diagnostic_messages = list(diagnostic_messages)
        heading = f"Policy error in {source_label}:" if source_label else "Policy error:"
        super().__init__(
            "\n".join([heading, *(f"  {message}" for message in self.diagnostic_messages)])
        )
