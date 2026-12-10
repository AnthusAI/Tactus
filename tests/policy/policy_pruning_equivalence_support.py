"""Shared pieces for proving that a pruned Dogwood history decides exactly like the full one."""

import random
from typing import Optional

from tactus.policy.decision_point import PolicyEvent
from tactus.policy.dogwood_decision_point import DogwoodPolicyDecisionPoint
from tactus.policy.vocabulary import RESPONSE_EVENT_KIND, REQUEST_EVENT_KIND

EVERY_TEMPORAL_FORM_POLICY = """
@id("baseline")
permit (principal, action, resource);

@id("formerly_within_after_secret_write")
forbid (principal, action == Tactus::Action::"file.read", resource)
when temporal { formerly within 30m Tactus::Action::"file.write"::response{ input.path: "secret" } };

@id("count_responses_within_two_hours")
forbid (principal, action == Tactus::Action::"web.search", resource)
when temporal {
    5 <= count for (t: Timepoint). where (
        formerly within 2h (Tactus::Action::"web.search"::response{ input.query: _ } && tp(t))
    )
};

@id("previous_within_twenty_seconds")
forbid (principal, action == Tactus::Action::"file.write", resource)
when temporal { previous within 20s Tactus::Action::"file.write"::request{} };

@id("since_gate_write_with_only_reads_between")
forbid (principal, action == Tactus::Action::"file.read", resource)
when temporal {
    Tactus::Action::"file.read"::request{} since within 1h Tactus::Action::"file.write"::response{ input.path: "gate" }
};

@id("sum_tokens_within_a_day")
forbid (principal, action == Tactus::Action::"model.call", resource)
when temporal {
    1000 <= sum tokens for (tokens: Long), (t: Timepoint). where (
        formerly within 24h (Tactus::Action::"model.call"::response{ output.input_tokens: tokens } && tp(t))
    )
};

@id("search_needs_approval_in_six_hours")
forbid (principal, action == Tactus::Action::"web.search", resource)
unless temporal { formerly within 6h Tactus::Action::"human.approve"::response{ output.approved: true } };

@id("count_within_macro_fifteen_minutes")
forbid (principal, action == Tactus::Action::"file.write", resource)
when temporal { count_within(15m, Tactus::Action::"file.write"::request{}) >= 6 };

@id("negated_and_combined_windows")
forbid (principal, action == Tactus::Action::"human.approve", resource)
when temporal {
    (formerly within 45s Tactus::Action::"file.read"::request{})
    && !(formerly within 5s Tactus::Action::"web.search"::response{ input.query: _ })
};

@id("two_windows_in_one_rule")
forbid (principal, action == Tactus::Action::"file.read", resource)
when temporal {
    (formerly within 90s Tactus::Action::"web.search"::request{})
    && (formerly within 1h Tactus::Action::"file.write"::request{})
    && 3 <= count for (t: Timepoint). where (
        formerly within 40m (Tactus::Action::"file.read"::response{ input.path: _ } && tp(t))
    )
};
"""

SIMULATED_GAPS_IN_SECONDS = (0, 0, 0, 1, 1, 1, 2, 2, 3, 5, 8, 15, 40, 90, 300, 1500, 7000, 40000)
SAFETY_MARGIN_SECONDS = 60


class SimulatedWallClock:
    def __init__(self, start_seconds: int = 1_700_000_000):
        self.current_seconds = start_seconds

    def __call__(self) -> int:
        return self.current_seconds


def decision_point_over(
    policy_source: str, clock: SimulatedWallClock, layer: str = "author", run_identifier="run"
) -> DogwoodPolicyDecisionPoint:
    return DogwoodPolicyDecisionPoint(
        policy_source,
        [],
        principal_identifier="procedure",
        run_identifier=run_identifier,
        procedure_name="procedure",
        layer=layer,
        whole_seconds_clock=clock,
    )


def random_policy_event(random_source: random.Random) -> PolicyEvent:
    chosen_action = random_source.choice(
        ["file.read", "file.write", "web.search", "model.call", "human.approve"]
    )
    if chosen_action in ("file.read", "file.write"):
        path = random_source.choice(["secret", "gate", "notes", "log"])
        return PolicyEvent(
            REQUEST_EVENT_KIND, chosen_action, "", "File", input_arguments={"path": path}
        )
    if chosen_action == "web.search":
        return PolicyEvent(
            REQUEST_EVENT_KIND,
            chosen_action,
            "",
            "Web",
            input_arguments={"provider": "p", "query": random_source.choice(["a", "b", "c"])},
        )
    if chosen_action == "model.call":
        return PolicyEvent(
            REQUEST_EVENT_KIND,
            chosen_action,
            "",
            "Model",
            input_arguments={"provider": "p", "model": "m"},
        )
    return PolicyEvent(
        REQUEST_EVENT_KIND, chosen_action, "", "Human", input_arguments={"message": "ok?"}
    )


def outcome_of(request_event: PolicyEvent, random_source: random.Random) -> PolicyEvent:
    output_values = {}
    if request_event.action_name == "model.call":
        output_values = {
            "input_tokens": random_source.choice([50, 200, 400]),
            "output_tokens": 10,
        }
    if request_event.action_name == "human.approve":
        output_values = {"approved": random_source.random() < 0.5}
    return PolicyEvent(
        RESPONSE_EVENT_KIND,
        request_event.action_name,
        "",
        request_event.action_group,
        input_arguments=request_event.input_arguments,
        output_values=output_values,
    )


def run_random_history_against_full_and_pruned(
    policy_source: str,
    event_count: int,
    random_seed: int,
    maximum_window_seconds: int,
    pruning_period: Optional[int] = None,
):
    random_source = random.Random(random_seed)
    clock = SimulatedWallClock()
    full_decision_point = decision_point_over(policy_source, clock)
    pruned_decision_point = decision_point_over(policy_source, clock)
    pruning_period = pruning_period or random_source.randint(20, 120)
    mismatches = []
    denied_count = 0
    pruned_total = 0
    for event_number in range(event_count):
        clock.current_seconds += random_source.choice(SIMULATED_GAPS_IN_SECONDS)
        request_event = random_policy_event(random_source)
        full_decision = full_decision_point.request(request_event)
        pruned_decision = pruned_decision_point.request(request_event)
        if (full_decision.verdict, sorted(full_decision.deciding_rule_identifiers)) != (
            pruned_decision.verdict,
            sorted(pruned_decision.deciding_rule_identifiers),
        ):
            mismatches.append(
                (event_number, request_event.action_name, full_decision, pruned_decision)
            )
        denied_count += 0 if full_decision.allowed else 1
        if full_decision.allowed and random_source.random() < 0.9:
            outcome_event = outcome_of(request_event, random_source)
            full_decision_point.record_outcome(outcome_event)
            pruned_decision_point.record_outcome(outcome_event)
        if event_number % pruning_period == 0:
            pruned_total += pruned_decision_point.prune_history_older_than(
                clock.current_seconds - maximum_window_seconds - SAFETY_MARGIN_SECONDS
            )
    return mismatches, denied_count, pruned_total, full_decision_point, pruned_decision_point
