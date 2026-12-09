import pytest

from tactus.policy.temporal_window_analysis import (
    TemporalWindowAnalysis,
    analyze_temporal_windows,
    combine_temporal_window_analyses,
)

BASELINE = '@id("baseline")\npermit (principal, action, resource);\n'


def policy_with_temporal_condition(temporal_condition: str, rule_identifier: str = "limit") -> str:
    return (
        BASELINE
        + f'@id("{rule_identifier}")\nforbid (principal, action, resource)\n'
        + f"when temporal {{ {temporal_condition} }};\n"
    )


@pytest.mark.parametrize(
    "temporal_condition,expected_seconds",
    [
        ('formerly within 24h Tactus::Action::"file.read"::response{}', 86400),
        ('previous within 90s Tactus::Action::"file.read"::request{}', 90),
        ('A::"x"::request{} since within 5m B::"y"::request{}', 300),
        ("3 <= count for (t: Timepoint). where (formerly within 10m (A && tp(t)))", 600),
        ('count_within(15m, Tactus::Action::"file.read"::request{}) >= 2', 900),
        ("formerly within 2h A && !(formerly within 1500ms B)", 7200),
    ],
)
def test_the_longest_window_of_each_temporal_form_is_found(temporal_condition, expected_seconds):
    analysis = analyze_temporal_windows(policy_with_temporal_condition(temporal_condition))
    assert analysis.is_bounded
    assert analysis.longest_window_seconds == expected_seconds


def test_the_longest_window_across_many_rules_wins():
    policy_source = (
        policy_with_temporal_condition("formerly within 1h A", "one")
        + policy_with_temporal_condition("formerly within 12h A", "two")
        + policy_with_temporal_condition("formerly within 5m A", "three")
    )
    assert analyze_temporal_windows(policy_source).longest_window_seconds == 12 * 3600


def test_a_policy_with_no_temporal_conditions_needs_no_history_at_all():
    analysis = analyze_temporal_windows(BASELINE)
    assert analysis == TemporalWindowAnalysis(0.0, ())
    assert analysis.is_bounded


@pytest.mark.parametrize(
    "temporal_condition",
    ['formerly Tactus::Action::"file.read"::response{}', "previous A", "A since B"],
)
def test_a_temporal_operator_without_a_window_is_unbounded_and_names_its_rule(temporal_condition):
    analysis = analyze_temporal_windows(
        policy_with_temporal_condition("formerly within 1h A", "fine")
        + policy_with_temporal_condition(temporal_condition, "open_ended")
    )
    assert not analysis.is_bounded
    assert analysis.unbounded_rule_descriptions == ("open_ended",)


def test_a_temporal_block_with_no_recognised_operator_is_treated_as_unbounded():
    analysis = analyze_temporal_windows(policy_with_temporal_condition("mystery_operator(A)"))
    assert analysis.unbounded_rule_descriptions == ("limit",)


def test_a_rule_without_an_id_is_named_by_its_position():
    unnamed_rule = "forbid (principal, action, resource) when temporal { formerly A };"
    assert analyze_temporal_windows(BASELINE + unnamed_rule).unbounded_rule_descriptions == (
        "rule 2",
    )


def test_keywords_inside_comments_and_strings_are_ignored():
    policy_source = (
        '// formerly without a window\n@id("says formerly in its name")\n'
        'forbid (principal, action, resource) when temporal { formerly within 1m A && B == "since" };\n'
    )
    analysis = analyze_temporal_windows(policy_source)
    assert analysis.is_bounded
    assert analysis.longest_window_seconds == 60


def test_combining_layers_takes_the_longest_window_and_keeps_every_unbounded_rule():
    bounded = TemporalWindowAnalysis(60.0)
    longer = TemporalWindowAnalysis(3600.0)
    unbounded = TemporalWindowAnalysis(10.0, ("open",))
    combined = combine_temporal_window_analyses([bounded, longer, unbounded])
    assert combined.longest_window_seconds == 3600.0
    assert combined.unbounded_rule_descriptions == ("open",)
    assert combine_temporal_window_analyses([bounded, None]) is None
