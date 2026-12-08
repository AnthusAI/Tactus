"""
The policy that governs what procedure code does while a procedure runs.

The runtime makes its decision point current for the duration of the
procedure's Lua code. File, web, model, host and direct tool calls made by
that code ask the current decision point before they run. A sub-procedure
makes its own decision point current and restores its caller's when it ends.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Iterator, Mapping, Optional

current_procedure_policy_decision_point: ContextVar[Optional[Any]] = ContextVar(
    "current_procedure_policy_decision_point", default=None
)


@contextmanager
def procedure_code_governed_by(policy_decision_point: Optional[Any]) -> Iterator[None]:
    context_token = current_procedure_policy_decision_point.set(policy_decision_point)
    try:
        yield
    finally:
        current_procedure_policy_decision_point.reset(context_token)


def run_under_the_current_procedure_policy(
    *,
    action_name: str,
    action_group: str,
    input_arguments: Mapping[str, Any],
    perform_action: Callable[[], Any],
    output_values_for_result: Callable[[Any], Mapping[str, Any]] = lambda action_result: {},
) -> Any:
    policy_decision_point = current_procedure_policy_decision_point.get()
    if policy_decision_point is None:
        return perform_action()
    from tactus.policy.procedure_code_actions import run_procedure_code_action_under_policy

    return run_procedure_code_action_under_policy(
        policy_decision_point,
        action_name=action_name,
        action_group=action_group,
        input_arguments=input_arguments,
        perform_action=perform_action,
        output_values_for_result=output_values_for_result,
    )
