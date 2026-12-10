"""Reads the `when` expression of an On.event rule from the parse tree, without running it."""

from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from tactus.reactive.rule_conditions import (
    CONDITION_KIND_ALWAYS,
    CONDITION_KIND_FUNCTION,
    CONDITION_KIND_MATCHER,
)
from tactus.reactive.rule_matchers import (
    COMBINATOR_OPERATIONS,
    LEAF_OPERATIONS,
    FieldRef,
    RuleMatcher,
    RuleMatcherDefinitionError,
    build_combinator_matcher,
    build_leaf_matcher,
    explain_unusable_matcher,
)

EAGER_OPERATORS = frozenset({"==", "~=", "<", ">", "<=", ">=", "and", "or", "not"})
NO_STATIC_VALUE = object()


@dataclass
class StaticCondition:
    condition_kind: str
    matcher: Optional[RuleMatcher] = None
    problems: list[str] = field(default_factory=list)


class RuleExpressionReader:
    """Turns literal matcher expressions into matcher objects and finds eager-evaluation traps."""

    def __init__(self, parse_literal_expression: Callable[[Any], Any]):
        self.parse_literal_expression = parse_literal_expression

    def read_when_expression(self, expression: Any, rule_name: str) -> StaticCondition:
        if expression is None:
            return StaticCondition(CONDITION_KIND_ALWAYS)
        if expression.functiondef() is not None:
            return StaticCondition(CONDITION_KIND_FUNCTION)
        problems: list[str] = []
        matcher = self._read_matcher(expression, f'On.event "{rule_name}"', problems)
        condition_kind = CONDITION_KIND_MATCHER if not problems else CONDITION_KIND_FUNCTION
        return StaticCondition(condition_kind, matcher, problems)

    def _read_matcher(
        self, expression: Any, where: str, problems: list[str]
    ) -> Optional[RuleMatcher]:
        if expression.TRUE() is not None or expression.FALSE() is not None:
            problems.append(explain_unusable_matcher(True, where))
            return None
        if expression.functiondef() is not None:
            problems.append(explain_unusable_matcher(lambda event: None, where))
            return None
        eager_operator = self._eager_operator_of(expression)
        if eager_operator is not None:
            problems.append(explain_unusable_matcher(True, where))
            return None
        prefix_expression = expression.prefixexp()
        if prefix_expression is None:
            if expression.getChildCount() == 1 or expression.getChildCount() == 2:
                problems.append(f"{where}: expected a matcher such as equals(...).")
            return None
        function_call = prefix_expression.functioncall()
        if function_call is not None:
            return self._read_helper_call(function_call, where, problems)
        referenced_field = self._read_field_reference(prefix_expression)
        if referenced_field is not None and referenced_field is not NO_STATIC_VALUE:
            problems.append(explain_unusable_matcher(referenced_field, where))
        return None

    def _eager_operator_of(self, expression: Any) -> Optional[str]:
        child_count = expression.getChildCount()
        if child_count == 3 and expression.getChild(1).getText() in EAGER_OPERATORS:
            return expression.getChild(1).getText()
        if child_count == 2 and expression.getChild(0).getText() == "not":
            return "not"
        return None

    def _read_field_reference(self, prefix_expression: Any) -> Any:
        name_tokens = [token.getText() for token in prefix_expression.NAME()]
        if not name_tokens or name_tokens[0] != "event":
            return NO_STATIC_VALUE
        if prefix_expression.getChildCount() != 2 * len(name_tokens) - 1:
            return NO_STATIC_VALUE
        return FieldRef(tuple(name_tokens[1:]))

    def _read_helper_call(
        self, function_call: Any, where: str, problems: list[str]
    ) -> Optional[RuleMatcher]:
        name_tokens = [token.getText() for token in function_call.NAME()]
        argument_lists = function_call.args()
        if len(name_tokens) != 1 or len(argument_lists) != 1:
            return None
        helper_name = name_tokens[0]
        argument_expressions = self._argument_expressions(argument_lists[0])
        if argument_expressions is None:
            return None
        if helper_name in COMBINATOR_OPERATIONS:
            return self._read_combinator(helper_name, argument_expressions, where, problems)
        if helper_name in LEAF_OPERATIONS:
            return self._read_leaf(helper_name, argument_expressions, where, problems)
        return None

    def _argument_expressions(self, arguments: Any) -> Optional[list[Any]]:
        if arguments.explist() is None:
            return [] if arguments.getChildCount() == 2 else None
        return list(arguments.explist().exp())

    def _read_combinator(
        self, helper_name: str, argument_expressions: list[Any], where: str, problems: list[str]
    ) -> Optional[RuleMatcher]:
        child_matchers = []
        for position, argument_expression in enumerate(argument_expressions, 1):
            child_matchers.append(
                self._read_matcher(
                    argument_expression, f"{where}: {helper_name} argument {position}", problems
                )
            )
        if problems or any(child is None for child in child_matchers):
            return None
        try:
            return build_combinator_matcher(helper_name, tuple(child_matchers))
        except RuleMatcherDefinitionError as definition_error:
            problems.append(f"{where}: {definition_error}")
            return None

    def _read_leaf(
        self, helper_name: str, argument_expressions: list[Any], where: str, problems: list[str]
    ) -> Optional[RuleMatcher]:
        if len(argument_expressions) != 2:
            problems.append(f"{where}: {helper_name} takes a field and a value.")
            return None
        field_value = self._read_static_value(argument_expressions[0])
        expected_value = self._read_static_value(argument_expressions[1])
        if field_value is NO_STATIC_VALUE or expected_value is NO_STATIC_VALUE:
            return None
        try:
            return build_leaf_matcher(helper_name, field_value, expected_value)
        except RuleMatcherDefinitionError as definition_error:
            problems.append(f"{where}: {definition_error}")
            return None

    def _read_static_value(self, expression: Any) -> Any:
        prefix_expression = expression.prefixexp()
        if prefix_expression is not None:
            if prefix_expression.functioncall() is not None:
                return NO_STATIC_VALUE
            return self._read_field_reference(prefix_expression)
        if expression.string() is not None:
            return self.parse_literal_expression(expression)
        if expression.tableconstructor() is not None:
            literal_table = self.parse_literal_expression(expression)
            if isinstance(literal_table, list) and None not in literal_table:
                return literal_table
            return NO_STATIC_VALUE
        if expression.TRUE() is not None:
            return True
        if expression.FALSE() is not None:
            return False
        if expression.number() is not None:
            return self.parse_literal_expression(expression)
        return NO_STATIC_VALUE
