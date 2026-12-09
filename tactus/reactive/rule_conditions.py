"""Turns a rule's `when` into a callable the event loop can run, enforcing purity and budgets."""

import logging
import time
from typing import Any, Callable, Optional

from tactus.reactive.rule_condition_guard import evaluating_rule_condition
from tactus.reactive.rule_matchers import (
    RuleMatcher,
    RuleMatcherDefinitionError,
    explain_unusable_matcher,
)

logger = logging.getLogger(__name__)

DEFAULT_INSTRUCTION_BUDGET = 200_000
DEFAULT_WALL_CLOCK_BUDGET_SECONDS = 0.25
INSTRUCTIONS_BETWEEN_BUDGET_CHECKS = 1_000

CONDITION_KIND_ALWAYS = "always"
CONDITION_KIND_MATCHER = "matcher"
CONDITION_KIND_FUNCTION = "function"

PURE_GLOBAL_NAMES = (
    "string",
    "table",
    "math",
    "utf8",
    "tostring",
    "tonumber",
    "type",
    "pairs",
    "ipairs",
    "next",
    "select",
    "assert",
    "error",
    "rawequal",
    "rawlen",
    "rawget",
)

LUA_RESTRICT_AND_RUN_SOURCE = """
return function(debug_library, pure_global_names)
    local real_globals = _G
    local restricted_environment = {}
    for _, global_name in ipairs(pure_global_names) do
        restricted_environment[global_name] = real_globals[global_name]
    end
    setmetatable(restricted_environment, {
        __index = function(_, global_name)
            error("global '" .. tostring(global_name) .. "' is not available inside a rule "
                .. "condition; a condition may only use event data and pure helpers", 2)
        end,
        __newindex = function(_, global_name)
            error("a rule condition cannot assign the global '" .. tostring(global_name) .. "'", 2)
        end,
        __metatable = false,
    })

    local function environment_holder(environment)
        return function() return environment end
    end

    local function restrict_environment(condition_function)
        local upvalue_index = 1
        while true do
            local upvalue_name = debug_library.getupvalue(condition_function, upvalue_index)
            if upvalue_name == nil then return end
            if upvalue_name == "_ENV" then
                debug_library.upvaluejoin(
                    condition_function, upvalue_index, environment_holder(restricted_environment), 1
                )
                return
            end
            upvalue_index = upvalue_index + 1
        end
    end

    local function run_within_budget(
        condition_function, event, instruction_budget, instructions_between_checks, wall_clock_exceeded
    )
        local previous_hook, previous_mask, previous_count = debug_library.gethook()
        local instructions_spent = 0
        local function budget_hook()
            instructions_spent = instructions_spent + instructions_between_checks
            if instructions_spent > instruction_budget then
                error("exceeded its instruction budget of " .. instruction_budget, 0)
            end
            if wall_clock_exceeded() then
                error("exceeded its wall-clock budget", 0)
            end
        end
        debug_library.sethook(budget_hook, "", instructions_between_checks)
        local succeeded, result = pcall(condition_function, event)
        if previous_hook then
            debug_library.sethook(previous_hook, previous_mask, previous_count)
        else
            debug_library.sethook()
        end
        return succeeded, result
    end

    return restrict_environment, run_within_budget
end
"""


def _event_identifier(event: Any) -> Any:
    try:
        return event["id"]
    except Exception:
        return None


class InspectableRuleCondition:
    """A matcher wrapped as the callable the event loop expects."""

    condition_kind = CONDITION_KIND_MATCHER

    def __init__(self, rule_name: str, matcher: RuleMatcher):
        self.rule_name = rule_name
        self.matcher = matcher

    def __call__(self, event: Any) -> bool:
        return self.matcher.matches(event)

    def explain(self, event: Any):
        return self.matcher.explain(event)


class PlainFunctionRuleCondition:
    """A Lua `when` function run purely, under an instruction and wall-clock budget."""

    condition_kind = CONDITION_KIND_FUNCTION

    def __init__(
        self,
        rule_name: str,
        lua_function: Callable[[Any], Any],
        run_within_budget: Callable[..., Any],
        instruction_budget: int = DEFAULT_INSTRUCTION_BUDGET,
        wall_clock_budget_seconds: float = DEFAULT_WALL_CLOCK_BUDGET_SECONDS,
    ):
        self.rule_name = rule_name
        self.lua_function = lua_function
        self.run_within_budget = run_within_budget
        self.instruction_budget = instruction_budget
        self.wall_clock_budget_seconds = wall_clock_budget_seconds

    def __call__(self, event: Any) -> bool:
        deadline_monotonic_seconds = time.monotonic() + self.wall_clock_budget_seconds
        try:
            with evaluating_rule_condition():
                succeeded, result = self.run_within_budget(
                    self.lua_function,
                    event,
                    self.instruction_budget,
                    INSTRUCTIONS_BETWEEN_BUDGET_CHECKS,
                    lambda: time.monotonic() > deadline_monotonic_seconds,
                )
        except Exception as host_error:
            succeeded, result = False, host_error
        if not succeeded:
            logger.warning(
                "Rule condition failed and counts as not matching (rule_name=%s, event_id=%s): %s",
                self.rule_name,
                _event_identifier(event),
                result,
            )
            return False
        return bool(result)


class RuleConditionFactory:
    """Builds rule conditions against one Lua sandbox."""

    def __init__(self, lua_sandbox: Any):
        self.lua_sandbox = lua_sandbox
        self._restrict_environment: Optional[Callable[[Any], None]] = None
        self._run_within_budget: Optional[Callable[..., Any]] = None

    def _prepare_lua_helpers(self) -> None:
        if self._run_within_budget is not None:
            return
        lua_runtime = self.lua_sandbox.lua
        build_helpers = lua_runtime.eval("(function() " + LUA_RESTRICT_AND_RUN_SOURCE + " end)()")
        pure_global_names = lua_runtime.table_from(list(PURE_GLOBAL_NAMES))
        self._restrict_environment, self._run_within_budget = build_helpers(
            self.lua_sandbox._full_debug_library, pure_global_names
        )

    def build_condition(self, rule_name: str, when_value: Any) -> tuple[Optional[Any], str]:
        """Returns (callable or None, condition kind) for a rule's `when` value."""
        if when_value is None:
            return None, CONDITION_KIND_ALWAYS
        if isinstance(when_value, RuleMatcher):
            return InspectableRuleCondition(rule_name, when_value), CONDITION_KIND_MATCHER
        problem = explain_unusable_matcher(when_value, f'On.event "{rule_name}"')
        if not callable(when_value) or isinstance(when_value, bool):
            raise RuleMatcherDefinitionError(problem)
        self._prepare_lua_helpers()
        assert self._restrict_environment is not None and self._run_within_budget is not None
        self._restrict_environment(when_value)
        return (
            PlainFunctionRuleCondition(rule_name, when_value, self._run_within_budget),
            CONDITION_KIND_FUNCTION,
        )
