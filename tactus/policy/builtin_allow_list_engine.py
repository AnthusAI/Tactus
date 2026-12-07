"""
The built-in policy engine that ships with Tactus core.

With no policy file it reproduces the broker's behavior from before policies
existed: the host tool allow list is enforced and everything else is permitted.
A policy file adds ordered permit and forbid rules. Any matching forbid denies,
otherwise any matching permit allows, otherwise the file's default applies.
The host tool allow list always applies first, because a tool the broker does
not have cannot be permitted into existence by policy.
"""

from __future__ import annotations

from typing import AbstractSet, Optional

from tactus.policy.engine import PolicyDecision, PolicyEngine
from tactus.policy.matching import matcher_applies_to
from tactus.policy.policy_file import (
    BUILTIN_ENGINE_NAME,
    HistoryQueryDeclarations,
    PolicyFileDocument,
)
from tactus.policy.vocabulary import PolicyActionKind, PolicyRequest

HOST_TOOL_ALLOW_LIST_RULE_IDENTIFIER = "builtin.host-tool-allow-list"
HOST_TOOL_ALLOW_LIST_RULE_DESCRIPTION = "Only host tools registered with the broker can be called"
DEFAULT_PERMIT_RULE_IDENTIFIER = "builtin.default-permit"
DEFAULT_PERMIT_RULE_DESCRIPTION = "No rule matched; the policy default permits"
DEFAULT_DENY_RULE_IDENTIFIER = "builtin.default-deny"
DEFAULT_DENY_RULE_DESCRIPTION = "No rule matched; the policy default denies"


class BuiltinAllowListPolicyEngine(PolicyEngine):
    engine_name = BUILTIN_ENGINE_NAME

    def __init__(
        self,
        policy_document: Optional[PolicyFileDocument] = None,
        *,
        registered_host_tool_names: Optional[AbstractSet[str]] = None,
    ):
        self._policy_document = policy_document or PolicyFileDocument()
        self._registered_host_tool_names = (
            frozenset(registered_host_tool_names)
            if registered_host_tool_names is not None
            else None
        )

    def history_queries(self) -> HistoryQueryDeclarations:
        return self._policy_document.history_queries

    def _decision(self, permitted: bool, rule_identifier: str, rule_description: str):
        return PolicyDecision(
            permitted=permitted,
            rule_identifier=rule_identifier,
            rule_description=rule_description,
            engine_name=self.engine_name,
        )

    def decide(self, policy_request: PolicyRequest) -> PolicyDecision:
        if (
            policy_request.action_kind is PolicyActionKind.TOOL_CALL
            and self._registered_host_tool_names is not None
            and policy_request.resource.attributes.get("tool")
            not in self._registered_host_tool_names
        ):
            return self._decision(
                False, HOST_TOOL_ALLOW_LIST_RULE_IDENTIFIER, HOST_TOOL_ALLOW_LIST_RULE_DESCRIPTION
            )

        matching_rules = [
            rule
            for rule in self._policy_document.builtin_rules
            if matcher_applies_to(rule.matcher, policy_request.action_kind, policy_request.resource)
        ]
        for rule in matching_rules:
            if rule.effect == "forbid":
                return self._decision(False, rule.rule_identifier, rule.description)
        for rule in matching_rules:
            if rule.effect == "permit":
                return self._decision(True, rule.rule_identifier, rule.description)
        if self._policy_document.default_effect == "deny":
            return self._decision(
                False, DEFAULT_DENY_RULE_IDENTIFIER, DEFAULT_DENY_RULE_DESCRIPTION
            )
        return self._decision(True, DEFAULT_PERMIT_RULE_IDENTIFIER, DEFAULT_PERMIT_RULE_DESCRIPTION)
