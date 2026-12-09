"""Marks the stretch of time in which a rule condition is being evaluated, so effects can refuse."""

import contextlib
import contextvars
from typing import Iterator

_evaluating_rule_condition: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "_evaluating_rule_condition", default=False
)


class RuleConditionPurityError(RuntimeError):
    """Raised when a rule condition tries to do something with a side effect."""


def is_evaluating_rule_condition() -> bool:
    return _evaluating_rule_condition.get()


@contextlib.contextmanager
def evaluating_rule_condition() -> Iterator[None]:
    reset_token = _evaluating_rule_condition.set(True)
    try:
        yield
    finally:
        _evaluating_rule_condition.reset(reset_token)


def refuse_while_evaluating_rule_condition(attempted_operation: str) -> None:
    """Call at the top of any operation with a side effect; raises inside a rule condition."""
    if _evaluating_rule_condition.get():
        raise RuleConditionPurityError(
            f"{attempted_operation} is not allowed inside an On.event 'when' function: "
            "a rule condition must be pure. Move the work into the handle function."
        )
