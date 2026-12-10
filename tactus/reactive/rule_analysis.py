"""Static warnings about event rules that are duplicated or can never match."""

from typing import Any, Optional

from tactus.reactive.rule_matchers import CombinatorMatcher, LeafMatcher, RuleMatcher


def reason_matcher_never_matches(matcher: RuleMatcher) -> Optional[str]:
    """A short reason when the matcher cannot be true for any event, otherwise None."""
    if isinstance(matcher, LeafMatcher):
        if matcher.operation == "contains_any_ignoring_case" and not matcher.expected:
            return f"{matcher.field_name} cannot contain any of an empty word list"
        return None
    assert isinstance(matcher, CombinatorMatcher)
    if matcher.operation == "any_of":
        if not matcher.child_matchers:
            return "any_of has no matchers"
        reasons = [reason_matcher_never_matches(child) for child in matcher.child_matchers]
        if all(reasons):
            return "every alternative in any_of can never match"
        return None
    if matcher.operation == "never":
        if matcher_always_matches(matcher.child_matchers[0]):
            return "never() wraps a matcher that is always true"
        return None
    return _reason_all_of_never_matches(matcher)


def _reason_all_of_never_matches(matcher: CombinatorMatcher) -> Optional[str]:
    for child in matcher.child_matchers:
        child_reason = reason_matcher_never_matches(child)
        if child_reason:
            return child_reason
    child_descriptions = {}
    for child in matcher.child_matchers:
        child_descriptions.setdefault(repr(child.to_dict()), child)
    for child in matcher.child_matchers:
        if isinstance(child, CombinatorMatcher) and child.operation == "never":
            if repr(child.child_matchers[0].to_dict()) in child_descriptions:
                return f"all_of requires both '{child.child_matchers[0].describe_lines()[0]}' and its negation"
    leaf_children = [child for child in matcher.child_matchers if isinstance(child, LeafMatcher)]
    for first_index, first_leaf in enumerate(leaf_children):
        for second_leaf in leaf_children[first_index + 1 :]:
            if first_leaf.field_path != second_leaf.field_path:
                continue
            if _leaves_demand_different_exact_values(first_leaf, second_leaf):
                return f"{first_leaf.field_name} cannot equal two different values at once"
    return None


def _exact_value_demanded(leaf: LeafMatcher) -> Optional[tuple[str, Any]]:
    if leaf.operation == "equals":
        return ("exact", leaf.expected)
    if leaf.operation == "equals_ignoring_case":
        return ("folded", leaf.expected.casefold())
    return None


def _leaves_demand_different_exact_values(
    first_leaf: LeafMatcher, second_leaf: LeafMatcher
) -> bool:
    first_demand = _exact_value_demanded(first_leaf)
    second_demand = _exact_value_demanded(second_leaf)
    if first_demand is None or second_demand is None:
        return False
    first_kind, first_value = first_demand
    second_kind, second_value = second_demand
    if first_kind == second_kind:
        return first_value != second_value
    exact_value = first_value if first_kind == "exact" else second_value
    folded_value = second_value if first_kind == "exact" else first_value
    if not isinstance(exact_value, str):
        return True
    return exact_value.casefold() != folded_value


def matcher_always_matches(matcher: RuleMatcher) -> bool:
    if isinstance(matcher, LeafMatcher):
        return False
    assert isinstance(matcher, CombinatorMatcher)
    if matcher.operation == "all_of":
        return all(matcher_always_matches(child) for child in matcher.child_matchers)
    if matcher.operation == "any_of":
        return any(matcher_always_matches(child) for child in matcher.child_matchers)
    return reason_matcher_never_matches(matcher.child_matchers[0]) is not None


def rule_analysis_warnings(rules: list[dict[str, Any]]) -> list[str]:
    """Warnings for rules that can never match and for rules that repeat an earlier rule."""
    warnings: list[str] = []
    seen_conditions: dict[tuple[str, str], str] = {}
    for rule in rules:
        rule_name = rule["name"]
        matcher = rule.get("matcher")
        condition_kind = rule.get("condition_kind", "always")
        if matcher is not None:
            never_matches_reason = reason_matcher_never_matches(matcher)
            if never_matches_reason:
                warnings.append(f'On.event "{rule_name}" can never match: {never_matches_reason}.')
        if condition_kind == "function":
            continue
        condition_key = (
            rule["source"],
            "always" if matcher is None else repr(matcher.to_dict()),
        )
        earlier_rule_name = seen_conditions.get(condition_key)
        if earlier_rule_name is not None:
            warnings.append(
                f'On.event "{rule_name}" has the same source and condition as '
                f'"{earlier_rule_name}"; both run for the same events unless an earlier '
                "handler returns Stop."
            )
        else:
            seen_conditions[condition_key] = rule_name
    return warnings
