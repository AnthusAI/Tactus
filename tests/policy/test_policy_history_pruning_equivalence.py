import dogwood
import pytest

from tactus.policy.temporal_window_analysis import analyze_temporal_windows
from tests.policy.policy_pruning_equivalence_support import (
    EVERY_TEMPORAL_FORM_POLICY,
    run_random_history_against_full_and_pruned,
)

SECONDS_PER_DAY = 86400


def test_the_equivalence_policy_is_valid_and_its_longest_window_is_a_day():
    from tactus.policy.vocabulary import build_tool_action_schema, built_in_action_declarations

    action_schema = build_tool_action_schema(built_in_action_declarations())
    assert dogwood.validate(EVERY_TEMPORAL_FORM_POLICY, action_schema)["passed"]
    window_analysis = analyze_temporal_windows(EVERY_TEMPORAL_FORM_POLICY)
    assert window_analysis.is_bounded
    assert window_analysis.longest_window_seconds == SECONDS_PER_DAY


@pytest.mark.parametrize("random_seed", [1, 2])
def test_pruned_and_full_history_give_identical_verdicts_over_thousands_of_events(random_seed):
    mismatches, denied_count, pruned_total, full_point, pruned_point = (
        run_random_history_against_full_and_pruned(
            EVERY_TEMPORAL_FORM_POLICY,
            event_count=3000,
            random_seed=random_seed,
            maximum_window_seconds=SECONDS_PER_DAY,
        )
    )
    assert mismatches == []
    assert denied_count > 100
    assert pruned_total > 1000
    assert len(pruned_point.recorded_events) < len(full_point.recorded_events) / 2


def policy_rules_one_at_a_time_with_the_baseline_permit():
    from tactus.policy.temporal_window_analysis import (
        blank_out_comments_and_string_contents,
        policy_chunk_boundaries,
    )

    blanked_source = blank_out_comments_and_string_contents(EVERY_TEMPORAL_FORM_POLICY)
    rule_texts = [
        EVERY_TEMPORAL_FORM_POLICY[chunk_start:chunk_end].strip()
        for chunk_start, chunk_end in policy_chunk_boundaries(blanked_source)
    ]
    baseline_text, *temporal_rule_texts = rule_texts
    return [
        (rule_text.splitlines()[0], baseline_text + "\n\n" + rule_text)
        for rule_text in temporal_rule_texts
    ]


@pytest.mark.parametrize(
    "rule_label,single_rule_policy",
    policy_rules_one_at_a_time_with_the_baseline_permit(),
    ids=lambda value: value if isinstance(value, str) and value.startswith("@id") else "policy",
)
def test_each_temporal_form_alone_is_pruned_to_its_own_window_without_changing_a_verdict(
    rule_label, single_rule_policy
):
    window_analysis = analyze_temporal_windows(single_rule_policy)
    mismatches, denied_count, pruned_total, _, _ = run_random_history_against_full_and_pruned(
        single_rule_policy,
        event_count=1500,
        random_seed=11,
        maximum_window_seconds=int(window_analysis.longest_window_seconds),
        pruning_period=25,
    )
    assert mismatches == []
    assert pruned_total > 200


def test_pruning_to_less_than_the_longest_window_does_change_verdicts():
    mismatches, _, _, _, _ = run_random_history_against_full_and_pruned(
        EVERY_TEMPORAL_FORM_POLICY,
        event_count=3000,
        random_seed=1,
        maximum_window_seconds=60,
        pruning_period=20,
    )
    assert mismatches
