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
    output_values: Mapping[str, Any] = field(default_factory=dict)
    procedure_name: Optional[str] = None
    call_depth: Optional[int] = None


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    action_name: str
    layer: str = AUTHOR_POLICY_LAYER
    deciding_rule_identifiers: tuple[str, ...] = ()
    reason: str = ""
    layer_decisions: tuple["PolicyDecision", ...] = ()
    deciding_rule_descriptions: tuple[str, ...] = ()

    @property
    def verdict(self) -> str:
        return "allow" if self.allowed else "deny"

    @property
    def explanation(self) -> str:
        if not self.deciding_rule_identifiers:
            return self.reason
        rule_descriptions = list(self.deciding_rule_descriptions) + [""] * (
            len(self.deciding_rule_identifiers) - len(self.deciding_rule_descriptions)
        )
        return ", ".join(
            f"{rule_identifier}: {rule_description}" if rule_description else rule_identifier
            for rule_identifier, rule_description in zip(
                self.deciding_rule_identifiers, rule_descriptions
            )
        )

    @property
    def denying_layer_decisions(self) -> tuple["PolicyDecision", ...]:
        return tuple(
            layer_decision for layer_decision in self.layer_decisions if not layer_decision.allowed
        )

    def decision_for_layer(self, layer: str) -> Optional["PolicyDecision"]:
        for layer_decision in self.layer_decisions:
            if layer_decision.layer == layer:
                return layer_decision
        if not self.layer_decisions and self.layer == layer:
            return self
        return None

    def denial_message(self) -> str:
        denying_layer_decisions = self.denying_layer_decisions
        if not denying_layer_decisions:
            return f"Denied by policy ({self.layer}: {self.explanation})"
        layer_explanations = "; ".join(
            f"{layer_decision.layer}: {layer_decision.explanation}"
            for layer_decision in denying_layer_decisions
        )
        return f"Denied by policy ({layer_explanations})"


@dataclass(frozen=True)
class RecordedPolicyEvent:
    event: PolicyEvent
    timestamp: int
    recorded_verdict: Optional[str] = None
    recorded_verdicts_by_layer: Mapping[str, str] = field(default_factory=dict)


class PolicyDecisionPoint(Protocol):
    def governs_action(self, action_group: str, action_name: str) -> bool: ...

    def request(self, policy_event: PolicyEvent) -> PolicyDecision: ...

    def record_outcome(self, policy_event: PolicyEvent) -> None: ...

    def restore(self, recorded_events: Sequence[RecordedPolicyEvent]) -> list[str]: ...


class PolicyDeniedError(RuntimeError):
    error_type_name = "PolicyDenied"

    def __init__(self, policy_decision: PolicyDecision):
        self.policy_decision = policy_decision
        super().__init__(policy_decision.denial_message())


class PolicyConfigurationError(Exception):
    def __init__(self, diagnostic_messages: Sequence[str], *, source_label: str = ""):
        self.diagnostic_messages = list(diagnostic_messages)
        heading = f"Policy error in {source_label}:" if source_label else "Policy error:"
        super().__init__(
            "\n".join([heading, *(f"  {message}" for message in self.diagnostic_messages)])
        )
