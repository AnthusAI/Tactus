import pytest

from tactus.reactive.rule_matchers import (
    FieldRef,
    RuleMatcherDefinitionError,
    build_combinator_matcher,
    build_leaf_matcher,
    matcher_from_dict,
)

REFUND_EVENT = {
    "source": "email",
    "id": "m-1",
    "subject": "Refund please",
    "from": "ada@example.org",
    "payload": {"email": "Ada@Example.org"},
}


def _leaf(operation, field, expected):
    return build_leaf_matcher(operation, field, expected)


@pytest.mark.parametrize(
    "operation,expected,verdict",
    [
        ("equals_ignoring_case", "REFUND PLEASE", True),
        ("equals_ignoring_case", "refund", False),
        ("starts_with_ignoring_case", "refund", True),
        ("starts_with_ignoring_case", "please", False),
        ("ends_with_ignoring_case", "PLEASE", True),
        ("ends_with_ignoring_case", "refund", False),
        ("contains_any_ignoring_case", ["chargeback", "REFUND"], True),
        ("contains_any_ignoring_case", ["chargeback"], False),
        ("contains_all_ignoring_case", ["refund", "please"], True),
        ("contains_all_ignoring_case", ["refund", "lawyer"], False),
        ("equals", "Refund please", True),
        ("equals", "refund please", False),
    ],
)
def test_each_leaf_operation_reads_the_field_it_is_given(operation, expected, verdict):
    assert _leaf(operation, "subject", expected).matches(REFUND_EVENT) is verdict


def test_a_missing_field_makes_a_leaf_false_and_never_of_it_true():
    leaf = _leaf("equals", "kind", "refund")
    assert not leaf.matches(REFUND_EVENT)
    assert build_combinator_matcher("never", (leaf,)).matches(REFUND_EVENT)


def test_a_non_text_field_makes_a_text_leaf_false():
    assert not _leaf("starts_with_ignoring_case", "count", "1").matches({"count": 12})


def test_equals_does_not_confuse_booleans_with_numbers():
    assert not _leaf("equals", "flag", 1).matches({"flag": True})
    assert _leaf("equals", "count", 12).matches({"count": 12})


def test_a_field_reference_and_a_field_name_build_the_same_leaf():
    from_name = _leaf("equals_ignoring_case", "payload.email", "ada@example.org")
    from_reference = _leaf(
        "equals_ignoring_case", FieldRef(())["payload"]["email"], "ada@example.org"
    )
    assert from_name.to_dict() == from_reference.to_dict()
    assert from_name.matches(REFUND_EVENT)


def test_combinators_join_leaves():
    refund = _leaf("contains_any_ignoring_case", "subject", ["refund"])
    internal = _leaf("ends_with_ignoring_case", "from", "@example.com")
    everything = build_combinator_matcher(
        "all_of", (refund, build_combinator_matcher("never", (internal,)))
    )
    assert everything.matches(REFUND_EVENT)
    assert not everything.matches({**REFUND_EVENT, "from": "boss@example.com"})
    assert build_combinator_matcher("any_of", (internal, refund)).matches(REFUND_EVENT)


def test_explanation_names_every_leaf_with_its_verdict():
    refund = _leaf("contains_any_ignoring_case", "subject", ["refund", "money back"])
    internal = _leaf("ends_with_ignoring_case", "from", "@example.com")
    explanation = build_combinator_matcher("all_of", (refund, internal)).explain(REFUND_EVENT)
    leaf_verdicts = {leaf.description: leaf.matched for leaf in explanation.leaf_explanations()}
    assert leaf_verdicts == {
        'subject contains any of "refund", "money back" (ignoring case)': True,
        'from ends with "@example.com" (ignoring case)': False,
    }
    assert not explanation.matched
    assert any("found" in line for line in explanation.render_lines())


def test_matchers_serialize_to_plain_data_and_back():
    matcher = build_combinator_matcher(
        "all_of",
        (
            _leaf("contains_any_ignoring_case", "subject", ["chargeback", "lawyer"]),
            build_combinator_matcher(
                "never", (_leaf("ends_with_ignoring_case", "from", "@x.com"),)
            ),
        ),
    )
    serialized = matcher.to_dict()
    assert serialized == {
        "op": "all_of",
        "matchers": [
            {
                "op": "contains_any_ignoring_case",
                "field": "subject",
                "value": ["chargeback", "lawyer"],
            },
            {
                "op": "never",
                "matcher": {"op": "ends_with_ignoring_case", "field": "from", "value": "@x.com"},
            },
        ],
    }
    assert matcher_from_dict(serialized).to_dict() == serialized


def test_the_english_tree_is_readable():
    matcher = build_combinator_matcher(
        "any_of",
        (
            _leaf("contains_any_ignoring_case", "subject", ["refund"]),
            build_combinator_matcher("never", (_leaf("equals", "kind", "spam"),)),
        ),
    )
    assert matcher.describe_lines() == [
        "any of:",
        '  - subject contains any of "refund" (ignoring case)',
        "  - never:",
        '      - kind equals "spam"',
    ]


@pytest.mark.parametrize("raw_value", [True, False])
def test_a_raw_boolean_inside_a_combinator_names_the_eager_comparison_trap(raw_value):
    with pytest.raises(RuleMatcherDefinitionError, match="Lua == is evaluated eagerly"):
        build_combinator_matcher("all_of", (_leaf("equals", "kind", "x"), raw_value))


def test_a_bare_field_reference_is_rejected_with_the_helpers_to_use():
    with pytest.raises(RuleMatcherDefinitionError, match="equals_ignoring_case"):
        build_combinator_matcher("any_of", (FieldRef(("kind",)),))


def test_a_function_cannot_be_nested_in_a_combinator():
    with pytest.raises(RuleMatcherDefinitionError, match="when = function"):
        build_combinator_matcher("never", (lambda event: True,))


def test_bad_leaf_arguments_are_rejected_at_definition_time():
    with pytest.raises(RuleMatcherDefinitionError):
        _leaf("contains_any_ignoring_case", "subject", "refund")
    with pytest.raises(RuleMatcherDefinitionError):
        _leaf("equals_ignoring_case", FieldRef(()), "x")
    with pytest.raises(RuleMatcherDefinitionError):
        _leaf("starts_with_ignoring_case", 12, "x")
    with pytest.raises(RuleMatcherDefinitionError):
        build_combinator_matcher("never", ())
