"""
Policy checks for actions that procedure code starts through Tactus
primitives, such as sub-procedure calls and Human interactions.

These actions have no agent. A denial raises PolicyDeniedError, which procedure
code can catch with pcall; the action itself never starts.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional

from tactus.core.exceptions import (
    ProcedureWaitingForChildren,
    ProcedureWaitingForHuman,
    ProcedureWaitingForTime,
)
from tactus.policy.decision_point import PolicyDeniedError, PolicyEvent
from tactus.policy.vocabulary import ERROR_EVENT_KIND, REQUEST_EVENT_KIND, RESPONSE_EVENT_KIND

NO_AGENT_NAME = ""


@dataclass
class AuthorizedProcedureCodeAction:
    policy_decision_point: Optional[Any]
    action_name: str
    action_group: str
    input_arguments: Mapping[str, Any]

    def policy_event(
        self, event_kind: str, output_values: Optional[Mapping[str, Any]] = None
    ) -> PolicyEvent:
        return PolicyEvent(
            kind=event_kind,
            action_name=self.action_name,
            agent_name=NO_AGENT_NAME,
            action_group=self.action_group,
            input_arguments=dict(self.input_arguments),
            output_values=dict(output_values or {}),
        )

    def record_response(self, output_values: Optional[Mapping[str, Any]] = None) -> None:
        if self.policy_decision_point is not None:
            self.policy_decision_point.record_outcome(
                self.policy_event(RESPONSE_EVENT_KIND, output_values)
            )

    def record_error(self) -> None:
        if self.policy_decision_point is not None:
            self.policy_decision_point.record_outcome(self.policy_event(ERROR_EVENT_KIND))


def authorize_procedure_code_action(
    policy_decision_point: Optional[Any],
    *,
    action_name: str,
    action_group: str,
    input_arguments: Mapping[str, Any],
) -> AuthorizedProcedureCodeAction:
    if policy_decision_point is None or not policy_decision_point.governs_action(
        action_group, action_name
    ):
        return AuthorizedProcedureCodeAction(None, action_name, action_group, input_arguments)
    authorized_action = AuthorizedProcedureCodeAction(
        policy_decision_point, action_name, action_group, input_arguments
    )
    policy_decision = policy_decision_point.request(
        authorized_action.policy_event(REQUEST_EVENT_KIND)
    )
    if not policy_decision.allowed:
        raise PolicyDeniedError(policy_decision)
    return authorized_action


FRESH_CHECKPOINT_STATE = "fresh"
REPLAYED_CHECKPOINT_STATE = "replayed"
PENDING_CHECKPOINT_STATE = "pending"

PROCEDURE_SUSPENSION_EXCEPTION_TYPES = (
    ProcedureWaitingForHuman,
    ProcedureWaitingForChildren,
    ProcedureWaitingForTime,
)


def run_procedure_code_action_under_policy(
    policy_decision_point: Optional[Any],
    *,
    action_name: str,
    action_group: str,
    input_arguments: Mapping[str, Any],
    perform_action: Callable[[], Any],
    output_values_for_result: Callable[[Any], Mapping[str, Any]] = lambda action_result: {},
    saved_checkpoint_state: str = FRESH_CHECKPOINT_STATE,
) -> Any:
    if saved_checkpoint_state == REPLAYED_CHECKPOINT_STATE:
        return perform_action()
    if saved_checkpoint_state == PENDING_CHECKPOINT_STATE:
        authorized_action = AuthorizedProcedureCodeAction(
            policy_decision_point, action_name, action_group, input_arguments
        )
    else:
        authorized_action = authorize_procedure_code_action(
            policy_decision_point,
            action_name=action_name,
            action_group=action_group,
            input_arguments=input_arguments,
        )
    try:
        action_result = perform_action()
    except PROCEDURE_SUSPENSION_EXCEPTION_TYPES:
        raise
    except Exception:
        authorized_action.record_error()
        raise
    authorized_action.record_response(output_values_for_result(action_result))
    return action_result
