"""
Per-run spending cap that only the operator can set.

The budget counts tokens and dollars across every agent in a run, including agents of
sub-procedures, and refuses the next model call once a limit has been reached.
"""

import os
import threading
from dataclasses import dataclass, field
from typing import Optional

RUN_BUDGET_CONFIGURATION_KEY = "run_budget"
MAX_TOKENS_CONFIGURATION_KEY = "max_tokens"
MAX_COST_CONFIGURATION_KEY = "max_cost_usd"
MAX_TOKENS_ENVIRONMENT_VARIABLE = "TACTUS_MAX_RUN_TOKENS"
MAX_COST_ENVIRONMENT_VARIABLE = "TACTUS_MAX_RUN_COST_USD"


class RunBudgetExceededError(RuntimeError):
    pass


def _positive_number_or_none(raw_value, number_type):
    if raw_value is None or raw_value == "":
        return None
    try:
        parsed_value = number_type(raw_value)
    except (TypeError, ValueError):
        raise ValueError(f"Run budget limits must be numbers, got {raw_value!r}") from None
    if parsed_value <= 0:
        raise ValueError(f"Run budget limits must be greater than zero, got {raw_value!r}")
    return parsed_value


@dataclass
class RunBudget:
    max_total_tokens: Optional[int] = None
    max_cost_usd: Optional[float] = None
    tokens_spent: int = 0
    cost_usd_spent: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def has_any_limit(self) -> bool:
        return self.max_total_tokens is not None or self.max_cost_usd is not None

    def refuse_next_model_call_when_exhausted(self) -> None:
        with self._lock:
            if self.max_total_tokens is not None and self.tokens_spent >= self.max_total_tokens:
                raise RunBudgetExceededError(
                    f"Run token budget exhausted: {self.tokens_spent} tokens used of "
                    f"{self.max_total_tokens} allowed. The operator sets this limit with "
                    f"--max-run-tokens, {MAX_TOKENS_ENVIRONMENT_VARIABLE} or "
                    f"{RUN_BUDGET_CONFIGURATION_KEY}.{MAX_TOKENS_CONFIGURATION_KEY}."
                )
            if self.max_cost_usd is not None and self.cost_usd_spent >= self.max_cost_usd:
                raise RunBudgetExceededError(
                    f"Run cost budget exhausted: ${self.cost_usd_spent:.4f} spent of "
                    f"${self.max_cost_usd:.4f} allowed. The operator sets this limit with "
                    f"--max-run-cost, {MAX_COST_ENVIRONMENT_VARIABLE} or "
                    f"{RUN_BUDGET_CONFIGURATION_KEY}.{MAX_COST_CONFIGURATION_KEY}."
                )

    def record_spend(self, tokens: int, cost_usd: float) -> None:
        with self._lock:
            self.tokens_spent += int(tokens or 0)
            self.cost_usd_spent += float(cost_usd or 0.0)


def run_budget_named_by_operator(
    max_tokens_on_command_line: Optional[int] = None,
    max_cost_on_command_line: Optional[float] = None,
) -> RunBudget:
    from tactus.policy.operator_policy_sources import (
        configuration_file_contents,
        operator_policy_configuration_paths_most_specific_first,
    )

    max_tokens = _positive_number_or_none(max_tokens_on_command_line, int)
    max_cost = _positive_number_or_none(max_cost_on_command_line, float)
    if max_tokens is None:
        max_tokens = _positive_number_or_none(
            os.environ.get(MAX_TOKENS_ENVIRONMENT_VARIABLE), int
        )
    if max_cost is None:
        max_cost = _positive_number_or_none(os.environ.get(MAX_COST_ENVIRONMENT_VARIABLE), float)
    for configuration_path in operator_policy_configuration_paths_most_specific_first():
        if max_tokens is not None and max_cost is not None:
            break
        if not configuration_path.is_file():
            continue
        settings = configuration_file_contents(configuration_path).get(
            RUN_BUDGET_CONFIGURATION_KEY
        )
        if not isinstance(settings, dict):
            continue
        if max_tokens is None:
            max_tokens = _positive_number_or_none(settings.get(MAX_TOKENS_CONFIGURATION_KEY), int)
        if max_cost is None:
            max_cost = _positive_number_or_none(settings.get(MAX_COST_CONFIGURATION_KEY), float)
    return RunBudget(max_total_tokens=max_tokens, max_cost_usd=max_cost)
