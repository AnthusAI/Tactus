"""
The contract every policy engine implements, and the decisions and errors it produces.

An engine is a pure decision function over a PolicyRequest. The broker owns
enforcement, auditing and history; engines only answer permit or deny and name
the rule responsible, so that a denied caller can be told why.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Optional

from tactus.policy.vocabulary import PolicyRequest


@dataclass(frozen=True)
class PolicyDecision:
    permitted: bool
    rule_identifier: str
    rule_description: str = ""
    engine_name: str = ""

    @property
    def effect_name(self) -> str:
        return "permit" if self.permitted else "deny"


class PolicyEngine(ABC):
    engine_name: str = "unnamed"

    @abstractmethod
    def decide(self, policy_request: PolicyRequest) -> PolicyDecision:
        raise NotImplementedError

    def history_queries(self) -> Any:
        return None


class PolicyConfigurationError(Exception):
    def __init__(self, message: str, *, location: Optional[str] = None):
        self.location = location
        full_message = f"{location}: {message}" if location else message
        super().__init__(full_message)


class PolicyEngineUnavailableError(PolicyConfigurationError):
    pass


class PolicyDeniedError(Exception):
    error_type_name = "PolicyDenied"

    def __init__(self, policy_request: PolicyRequest, policy_decision: PolicyDecision):
        self.policy_request = policy_request
        self.policy_decision = policy_decision
        rule_description_suffix = (
            f": {policy_decision.rule_description}" if policy_decision.rule_description else ""
        )
        super().__init__(
            f"{policy_request.action_kind.value} on {policy_request.resource.identifier} "
            f"denied by policy rule {policy_decision.rule_identifier!r}{rule_description_suffix}"
        )

    def to_error_payload(self) -> dict[str, Any]:
        return {
            "type": self.error_type_name,
            "message": str(self),
            "rule_id": self.policy_decision.rule_identifier,
            "rule_description": self.policy_decision.rule_description,
            "action": self.policy_request.action_kind.value,
            "resource": self.policy_request.resource.identifier,
        }
