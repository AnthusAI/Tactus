"""Inspectable event matchers: data that can be printed, explained, serialized and evaluated."""

import json
from typing import Any, Callable, Iterable, Optional

from tactus.core.lua_object_boundary import EveryPublicAttributeName

EAGER_COMPARISON_GUIDANCE = (
    "Lua == is evaluated eagerly, so the comparison turned into a plain true or false "
    "before Tactus could see it. Use equals(event.field, value) or "
    "equals_ignoring_case(event.field, value), or write when = function(event) ... end."
)

TEXT_OPERATION_PHRASES = {
    "equals_ignoring_case": "equals",
    "starts_with_ignoring_case": "starts with",
    "ends_with_ignoring_case": "ends with",
}
WORD_LIST_OPERATION_PHRASES = {
    "contains_any_ignoring_case": "contains any of",
    "contains_all_ignoring_case": "contains all of",
}
LEAF_OPERATIONS = frozenset(
    {"equals"} | set(TEXT_OPERATION_PHRASES) | set(WORD_LIST_OPERATION_PHRASES)
)
COMBINATOR_OPERATIONS = frozenset({"all_of", "any_of", "never"})

FIELD_NOT_PRESENT = object()


class RuleMatcherDefinitionError(TypeError):
    """Raised when a matcher is built from something that is not a matcher."""


class FieldRef:
    """A load-time reference to an event field, such as event.payload.email."""

    __slots__ = ("_field_path",)
    lua_readable_attribute_names = EveryPublicAttributeName()

    def __init__(self, field_path: tuple[str, ...] = ()):
        self._field_path = tuple(field_path)

    def __getitem__(self, field_name: Any) -> "FieldRef":
        if not isinstance(field_name, str):
            raise RuleMatcherDefinitionError(
                "An event field is named by a string, such as event.subject or event.payload.email"
            )
        return FieldRef(self._field_path + (field_name,))

    def __repr__(self) -> str:
        return "event" + "".join(f".{part}" for part in self._field_path)


def field_path_of(field_reference: FieldRef) -> tuple[str, ...]:
    return field_reference._field_path


def format_field_path(field_path: Iterable[str]) -> str:
    return ".".join(field_path)


def read_event_field(event: Any, field_path: tuple[str, ...]) -> Any:
    """Read a possibly nested field from a dict or Lua table; FIELD_NOT_PRESENT when absent."""
    current_value = event
    for path_part in field_path:
        if current_value is None or isinstance(current_value, (str, bytes, int, float, bool)):
            return FIELD_NOT_PRESENT
        try:
            current_value = current_value[path_part]
        except Exception:
            return FIELD_NOT_PRESENT
    if current_value is None:
        return FIELD_NOT_PRESENT
    return current_value


class MatchExplanation:
    """Why a matcher was true or false for one event, down to each leaf."""

    def __init__(
        self,
        description: str,
        matched: bool,
        observed: Optional[str] = None,
        child_explanations: tuple["MatchExplanation", ...] = (),
        is_leaf: bool = False,
    ):
        self.description = description
        self.matched = matched
        self.observed = observed
        self.child_explanations = child_explanations
        self.is_leaf = is_leaf

    def leaf_explanations(self) -> list["MatchExplanation"]:
        if self.is_leaf:
            return [self]
        collected_leaves: list[MatchExplanation] = []
        for child_explanation in self.child_explanations:
            collected_leaves.extend(child_explanation.leaf_explanations())
        return collected_leaves

    def render_lines(self, indent: int = 0) -> list[str]:
        verdict = "true" if self.matched else "false"
        detail = f" ({self.observed})" if self.observed else ""
        rendered_lines = [f"{'  ' * indent}{self.description}: {verdict}{detail}"]
        for child_explanation in self.child_explanations:
            rendered_lines.extend(child_explanation.render_lines(indent + 1))
        return rendered_lines

    def to_dict(self) -> dict[str, Any]:
        explanation_data: dict[str, Any] = {
            "description": self.description,
            "matched": self.matched,
        }
        if self.observed:
            explanation_data["observed"] = self.observed
        if self.child_explanations:
            explanation_data["children"] = [
                child_explanation.to_dict() for child_explanation in self.child_explanations
            ]
        return explanation_data


def _quoted_values(values: Iterable[Any]) -> str:
    return ", ".join(json.dumps(value) for value in values)


class RuleMatcher:
    """Base of every matcher node."""

    def explain(self, event: Any) -> MatchExplanation:
        raise NotImplementedError

    def matches(self, event: Any) -> bool:
        return self.explain(event).matched

    def to_dict(self) -> dict[str, Any]:
        raise NotImplementedError

    def describe_lines(self) -> list[str]:
        raise NotImplementedError

    def describe(self) -> str:
        return "\n".join(self.describe_lines())

    def leaf_matchers(self) -> list["LeafMatcher"]:
        raise NotImplementedError


class LeafMatcher(RuleMatcher):
    """One comparison of one event field against a fixed value or word list."""

    def __init__(self, operation: str, field_path: tuple[str, ...], expected: Any):
        if operation not in LEAF_OPERATIONS:
            raise ValueError(f"Unknown matcher operation '{operation}'")
        self.operation = operation
        self.field_path = tuple(field_path)
        self.expected = tuple(expected) if operation in WORD_LIST_OPERATION_PHRASES else expected

    @property
    def field_name(self) -> str:
        return format_field_path(self.field_path)

    def describe_condition(self) -> str:
        if self.operation == "equals":
            return f"{self.field_name} equals {json.dumps(self.expected)}"
        if self.operation in TEXT_OPERATION_PHRASES:
            return (
                f"{self.field_name} {TEXT_OPERATION_PHRASES[self.operation]} "
                f"{json.dumps(self.expected)} (ignoring case)"
            )
        return (
            f"{self.field_name} {WORD_LIST_OPERATION_PHRASES[self.operation]} "
            f"{_quoted_values(self.expected)} (ignoring case)"
        )

    def describe_lines(self) -> list[str]:
        return [self.describe_condition()]

    def leaf_matchers(self) -> list["LeafMatcher"]:
        return [self]

    def to_dict(self) -> dict[str, Any]:
        serialized_value = (
            list(self.expected) if isinstance(self.expected, tuple) else self.expected
        )
        return {"op": self.operation, "field": self.field_name, "value": serialized_value}

    def explain(self, event: Any) -> MatchExplanation:
        field_value = read_event_field(event, self.field_path)
        description = self.describe_condition()
        if field_value is FIELD_NOT_PRESENT:
            return MatchExplanation(
                description, False, f"{self.field_name} is missing", is_leaf=True
            )
        if self.operation == "equals":
            matched = _values_are_equal(field_value, self.expected)
            return MatchExplanation(
                description,
                matched,
                f"{self.field_name} is {json.dumps(field_value, default=str)}",
                is_leaf=True,
            )
        if not isinstance(field_value, str):
            return MatchExplanation(
                description, False, f"{self.field_name} is not text", is_leaf=True
            )
        matched, observed = self._compare_text(field_value)
        return MatchExplanation(description, matched, observed, is_leaf=True)

    def _compare_text(self, field_value: str) -> tuple[bool, str]:
        folded_value = field_value.casefold()
        if self.operation == "equals_ignoring_case":
            return (
                folded_value == self.expected.casefold(),
                f"{self.field_name} is {json.dumps(field_value)}",
            )
        if self.operation == "starts_with_ignoring_case":
            return (
                folded_value.startswith(self.expected.casefold()),
                f"{self.field_name} is {json.dumps(field_value)}",
            )
        if self.operation == "ends_with_ignoring_case":
            return (
                folded_value.endswith(self.expected.casefold()),
                f"{self.field_name} is {json.dumps(field_value)}",
            )
        found_words = [word for word in self.expected if word.casefold() in folded_value]
        if self.operation == "contains_any_ignoring_case":
            matched = bool(found_words)
        else:
            matched = len(found_words) == len(self.expected)
        if found_words:
            return matched, f"found {_quoted_values(found_words)}"
        return matched, "found none of the words"


def _values_are_equal(observed_value: Any, expected_value: Any) -> bool:
    if isinstance(observed_value, bool) != isinstance(expected_value, bool):
        return False
    return bool(observed_value == expected_value)


class CombinatorMatcher(RuleMatcher):
    """all_of, any_of or never joining other matchers."""

    def __init__(self, operation: str, child_matchers: tuple[RuleMatcher, ...]):
        if operation not in COMBINATOR_OPERATIONS:
            raise ValueError(f"Unknown matcher combinator '{operation}'")
        self.operation = operation
        self.child_matchers = tuple(child_matchers)

    def explain(self, event: Any) -> MatchExplanation:
        child_explanations = tuple(child.explain(event) for child in self.child_matchers)
        child_verdicts = [explanation.matched for explanation in child_explanations]
        if self.operation == "all_of":
            matched = all(child_verdicts)
            description = "all of"
        elif self.operation == "any_of":
            matched = any(child_verdicts)
            description = "any of"
        else:
            matched = not child_verdicts[0]
            description = "never"
        return MatchExplanation(description, matched, child_explanations=child_explanations)

    def to_dict(self) -> dict[str, Any]:
        if self.operation == "never":
            return {"op": "never", "matcher": self.child_matchers[0].to_dict()}
        return {
            "op": self.operation,
            "matchers": [child.to_dict() for child in self.child_matchers],
        }

    def describe_lines(self) -> list[str]:
        heading = {"all_of": "all of:", "any_of": "any of:", "never": "never:"}[self.operation]
        described_lines = [heading]
        for child in self.child_matchers:
            child_lines = child.describe_lines()
            described_lines.append(f"  - {child_lines[0]}")
            described_lines.extend(f"    {line}" for line in child_lines[1:])
        return described_lines

    def leaf_matchers(self) -> list[LeafMatcher]:
        collected_leaves: list[LeafMatcher] = []
        for child in self.child_matchers:
            collected_leaves.extend(child.leaf_matchers())
        return collected_leaves


def matcher_from_dict(matcher_data: dict[str, Any]) -> RuleMatcher:
    """Rebuild a matcher from the dictionary produced by RuleMatcher.to_dict."""
    operation = matcher_data.get("op")
    if operation in LEAF_OPERATIONS:
        return LeafMatcher(
            operation, tuple(str(matcher_data["field"]).split(".")), matcher_data["value"]
        )
    if operation == "never":
        return CombinatorMatcher("never", (matcher_from_dict(matcher_data["matcher"]),))
    if operation in COMBINATOR_OPERATIONS:
        return CombinatorMatcher(
            operation, tuple(matcher_from_dict(child) for child in matcher_data["matchers"])
        )
    raise ValueError(f"Unknown matcher operation '{operation}'")


def describe_matcher_argument(value: Any) -> str:
    if isinstance(value, bool):
        return "a Lua boolean"
    if isinstance(value, FieldRef):
        return f"the bare event field {value!r}"
    if callable(value):
        return "a function"
    return f"a {type(value).__name__} value"


def explain_unusable_matcher(value: Any, where: str) -> str:
    """The actionable message for something that is not a matcher, or an empty string if it is."""
    if isinstance(value, RuleMatcher):
        return ""
    if isinstance(value, bool):
        return (
            f"{where}: a Lua boolean was passed where a matcher is expected. "
            f"{EAGER_COMPARISON_GUIDANCE}"
        )
    if isinstance(value, FieldRef):
        return (
            f"{where}: {value!r} is an event field, not a condition. "
            "Compare it with equals(event.field, value) or equals_ignoring_case(event.field, "
            "value), or write when = function(event) ... end."
        )
    if callable(value):
        return (
            f"{where}: a function cannot be nested inside a matcher. "
            "Use when = function(event) ... end for the whole condition."
        )
    return f"{where}: expected a matcher such as equals(...) but got {describe_matcher_argument(value)}."


def require_matcher(value: Any, where: str) -> RuleMatcher:
    problem = explain_unusable_matcher(value, where)
    if problem:
        raise RuleMatcherDefinitionError(problem)
    return value


def _resolve_field_path(field_argument: Any, helper_name: str) -> tuple[str, ...]:
    if isinstance(field_argument, FieldRef):
        field_path = field_path_of(field_argument)
        if field_path:
            return field_path
        raise RuleMatcherDefinitionError(
            f"{helper_name}: pass a field such as event.subject, not the whole event."
        )
    if isinstance(field_argument, str) and field_argument:
        return tuple(field_argument.split("."))
    raise RuleMatcherDefinitionError(
        f'{helper_name}: the first argument must be a field name such as "subject" '
        f"or a field reference such as event.subject, but got "
        f"{describe_matcher_argument(field_argument)}."
    )


def _resolve_text_value(value: Any, helper_name: str) -> str:
    if isinstance(value, str):
        return value
    raise RuleMatcherDefinitionError(
        f"{helper_name}: the value to compare with must be a string, but got "
        f"{describe_matcher_argument(value)}."
    )


def _resolve_word_list(value: Any, helper_name: str) -> tuple[str, ...]:
    from tactus.core.dsl_stubs import lua_table_to_dict

    words = lua_table_to_dict(value) if hasattr(value, "items") else value
    if isinstance(words, tuple):
        words = list(words)
    if isinstance(words, dict) or not isinstance(words, list):
        raise RuleMatcherDefinitionError(
            f'{helper_name}: the words must be a list of strings such as {{"refund", "money back"}}.'
        )
    if not all(isinstance(word, str) for word in words):
        raise RuleMatcherDefinitionError(f"{helper_name}: every word must be a string.")
    return tuple(words)


def build_leaf_matcher(operation: str, field_argument: Any, expected_argument: Any) -> LeafMatcher:
    field_path = _resolve_field_path(field_argument, operation)
    if operation in WORD_LIST_OPERATION_PHRASES:
        expected_value: Any = _resolve_word_list(expected_argument, operation)
    elif operation == "equals":
        if hasattr(expected_argument, "items") or isinstance(expected_argument, FieldRef):
            raise RuleMatcherDefinitionError(
                "equals: the value to compare with must be a string, number or boolean."
            )
        if expected_argument is None:
            raise RuleMatcherDefinitionError("equals: the value to compare with cannot be nil.")
        expected_value = expected_argument
    else:
        expected_value = _resolve_text_value(expected_argument, operation)
    return LeafMatcher(operation, field_path, expected_value)


def build_combinator_matcher(operation: str, arguments: tuple[Any, ...]) -> CombinatorMatcher:
    if operation == "never" and len(arguments) != 1:
        raise RuleMatcherDefinitionError("never takes exactly one matcher: never(matcher).")
    child_matchers = tuple(
        require_matcher(argument, f"{operation} argument {position}")
        for position, argument in enumerate(arguments, 1)
    )
    return CombinatorMatcher(operation, child_matchers)


def matcher_stub_functions() -> dict[str, Callable[..., Any]]:
    """The Lua-callable matcher helpers, keyed by the name an author writes."""

    def make_leaf_helper(operation: str) -> Callable[..., Any]:
        def leaf_helper(field_argument=None, expected_argument=None):
            return build_leaf_matcher(operation, field_argument, expected_argument)

        leaf_helper.__name__ = operation
        return leaf_helper

    def make_combinator_helper(operation: str) -> Callable[..., Any]:
        def combinator_helper(*arguments):
            return build_combinator_matcher(operation, arguments)

        combinator_helper.__name__ = operation
        return combinator_helper

    helper_functions = {name: make_leaf_helper(name) for name in sorted(LEAF_OPERATIONS)}
    helper_functions.update({name: make_combinator_helper(name) for name in COMBINATOR_OPERATIONS})
    return helper_functions
