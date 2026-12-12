"""
The decision point for runs that have no policy at all.

Without an operator or author policy, no evaluator is built, so nothing asks
whether a procedure may run a program (a cli. tool) or call a Python function
(a plugin. tool). This decision point governs only those tools. While the
operator has not asked for strictness, it allows them and warns once per run
how to permit them. With the strict setting it denies them, because no
operator policy permits them.
"""

from __future__ import annotations

import logging
from typing import Mapping, Optional, Sequence

from tactus.policy.decision_point import PolicyDecision, PolicyEvent, RecordedPolicyEvent
from tactus.policy.vocabulary import (
    COMMAND_ACTION_GROUP,
    OPERATOR_POLICY_LAYER,
    POLICY_NAMESPACE,
    PYTHON_FUNCTION_ACTION_GROUP,
    TOOL_ACTION_GROUP,
)

logger = logging.getLogger(__name__)

REQUIRE_COMMAND_PERMIT_ADVICE = (
    "To permit them, write an operator policy that permits each tool by name "
    '(for example: permit (principal, action == Tactus::Action::"<tool name>", resource);) '
    "and pass it with `tactus run --policy <file>`, or set it in the user configuration. "
    "A later release will deny these tools unless an operator policy permits them. "
    "To get that behavior now, pass `--require-command-permit` or set "
    "`procedure_access.require_command_permit: true` in the user configuration (~/.tactus/config.yml)."
)


class WarningState:
    def __init__(self) -> None:
        self.announced_tool_names: set[str] = set()


class CommandPermitDecisionPoint:
    def __init__(
        self,
        action_groups_by_tool_name: Mapping[str, Sequence[str]],
        *,
        require_command_permit: bool,
        principal_identifier: Optional[str] = None,
        warning_state: Optional[WarningState] = None,
        decision_history: Optional[list[PolicyDecision]] = None,
    ):
        self._action_groups_by_tool_name = {
            tool_name: tuple(action_groups)
            for tool_name, action_groups in action_groups_by_tool_name.items()
            if COMMAND_ACTION_GROUP in action_groups
            or PYTHON_FUNCTION_ACTION_GROUP in action_groups
        }
        self._require_command_permit = require_command_permit
        self._principal_identifier = principal_identifier
        self.warning_state = warning_state or WarningState()
        self._decision_history: list[PolicyDecision] = (
            decision_history if decision_history is not None else []
        )

    @property
    def governed_tool_names(self) -> list[str]:
        return sorted(self._action_groups_by_tool_name)

    @property
    def require_command_permit(self) -> bool:
        return self._require_command_permit

    @property
    def layers(self) -> list[str]:
        return []

    @property
    def layer_decision_points(self) -> list:
        return []

    @property
    def decision_history(self) -> list[PolicyDecision]:
        return self._decision_history

    @property
    def principal_identifier(self) -> Optional[str]:
        return self._principal_identifier

    @property
    def policy_history_journal(self) -> None:
        return None

    def warn_once_about_unpermitted_tools(self) -> None:
        if self._require_command_permit:
            return
        unannounced_tool_names = [
            tool_name
            for tool_name in self.governed_tool_names
            if tool_name not in self.warning_state.announced_tool_names
        ]
        if not unannounced_tool_names:
            return
        self.warning_state.announced_tool_names.update(unannounced_tool_names)
        logger.warning(
            "[POLICY] No policy governs this run, so these tools that run programs or Python "
            "functions are allowed without an operator permit: %s. %s",
            ", ".join(unannounced_tool_names),
            REQUIRE_COMMAND_PERMIT_ADVICE,
        )

    def governs_action(self, action_group: str, action_name: str) -> bool:
        return action_group == TOOL_ACTION_GROUP and action_name in self._action_groups_by_tool_name

    def request(self, policy_event: PolicyEvent) -> PolicyDecision:
        action_groups = self._action_groups_by_tool_name.get(policy_event.action_name)
        if action_groups is None:
            policy_decision = PolicyDecision(
                allowed=True,
                action_name=policy_event.action_name,
                layer=OPERATOR_POLICY_LAYER,
                reason="no policy governs this action",
            )
        elif self._require_command_permit:
            what_the_action_runs = (
                "a program" if COMMAND_ACTION_GROUP in action_groups else "a Python function"
            )
            policy_decision = PolicyDecision(
                allowed=False,
                action_name=policy_event.action_name,
                layer=OPERATOR_POLICY_LAYER,
                reason=(
                    f'no operator policy permits {POLICY_NAMESPACE}::Action::"'
                    f'{policy_event.action_name}", which runs {what_the_action_runs}'
                ),
            )
        else:
            policy_decision = PolicyDecision(
                allowed=True,
                action_name=policy_event.action_name,
                layer=OPERATOR_POLICY_LAYER,
                reason="no policy governs this run; allowed during the deprecation period",
            )
        self._decision_history.append(policy_decision)
        return policy_decision

    def record_outcome(self, policy_event: PolicyEvent) -> None:
        return None

    def restore(self, recorded_events: Sequence[RecordedPolicyEvent]) -> list[str]:
        return []
