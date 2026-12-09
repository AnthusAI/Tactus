"""Outside-in specifications for Dogwood policy over reactive events, timers and outbox sends."""

import logging
import random

from behave import given, then, when

from tactus.adapters.memory import MemoryStorage
from tactus.policy.decision_point import PolicyEvent
from tactus.policy.durable_policy_history import PolicyHistoryJournal
from tactus.policy.layered_decision_point import LayeredPolicyDecisionPoint
from tactus.policy.policy_history_pruning import prune_policy_history
from tactus.policy.temporal_window_analysis import TemporalWindowAnalysis
from tactus.reactive.policy_gate import ReactivePolicyGate
from tactus.reactive.running_procedure import RunningReactiveProcedure

from tests.policy.policy_pruning_equivalence_support import (
    SimulatedWallClock,
    SIMULATED_GAPS_IN_SECONDS,
    decision_point_over,
    outcome_of,
    random_policy_event,
)
from tests.reactive.fake_clock import ManualClock

BASELINE_PERMIT = '@id("baseline")\npermit (principal, action, resource);\n'

THREE_SENDS_PER_DAY = """
@id("three_outbound_messages_per_day")
forbid (principal, action == Tactus::Action::"outbox.send", resource)
when temporal {
    3 <= count for (t: Timepoint). where (
        formerly within 24h (Tactus::Action::"outbox.send"::response{ input.channel: _ } && tp(t))
    )
};
"""

NO_SEND_AFTER_UNTRUSTED_EVENT = """
@id("no_outbound_right_after_untrusted_event")
forbid (principal, action == Tactus::Action::"outbox.send", resource)
when temporal {
    formerly within 5m Tactus::Action::"event.receive"::response{ input.source: "untrusted_webhook" }
};
"""

ONE_DIGEST_PER_HOUR = """
@id("one_digest_per_hour")
forbid (principal, action == Tactus::Action::"timer.fire", resource)
when temporal {
    formerly within 1h Tactus::Action::"timer.fire"::response{ input.name: context.input.name }
};
"""

AUTHOR_LAYER_POLICY = """
@id("author_read_after_secret_write")
forbid (principal, action == Tactus::Action::"file.read", resource)
when temporal { formerly within 24h Tactus::Action::"file.write"::response{ input.path: "secret" } };
"""

OPERATOR_LAYER_POLICY = """
@id("operator_search_rate")
forbid (principal, action == Tactus::Action::"web.search", resource)
when temporal {
    4 <= count for (t: Timepoint). where (
        formerly within 2h (Tactus::Action::"web.search"::response{ input.query: _ } && tp(t))
    )
};
"""

POLICY_DESK_TEMPLATE = """
Inbox {{ sources = {{"email", "untrusted_webhook"}}, dedupe_by = "id" }}
Outbox {{ channels = {{ email = {{pace = "1m"}} }} }}

Policy([[{policy_text}]])

On.event "reply" {{
    source = "email",
    handle = function(event)
        Outbox.send {{ channel = "email", id = "reply-" .. event.id, to = "ada@example.org", body = "hi" }}
    end
}}

On.event "from_webhook" {{
    source = "untrusted_webhook",
    handle = function(event)
        Outbox.send {{ channel = "email", id = "hook-" .. event.id, to = "ada@example.org", body = "hi" }}
    end
}}

On.event "send_denied" {{
    source = "outbox",
    handle = function(event)
        State.append("denials", event.kind .. ":" .. event.message_id)
    end
}}

Procedure {{ mode = "reactive" }}
"""


def start_governed_policy_desk(context, policy_text):
    context.policy_desk_clock = ManualClock()
    context.policy_desk_storage = MemoryStorage()
    context.policy_desk_delivered = []
    context.policy_desk = RunningReactiveProcedure(
        source=POLICY_DESK_TEMPLATE.format(policy_text=policy_text),
        procedure_id="policy-desk",
        outbox_clock=context.policy_desk_clock,
        storage_backend=context.policy_desk_storage,
    )
    context.policy_desk.on_outbound(context.policy_desk_delivered.append)
    context.policy_desk.start()


@given("a governed policy desk whose policy allows 3 outbox sends within 24h")
def step_policy_desk_with_three_sends_per_day(context):
    start_governed_policy_desk(context, BASELINE_PERMIT + THREE_SENDS_PER_DAY)


@given("a governed policy desk whose policy forbids outbox sends within 5m of an untrusted event")
def step_policy_desk_with_provenance_rule(context):
    start_governed_policy_desk(context, BASELINE_PERMIT + NO_SEND_AFTER_UNTRUSTED_EVENT)


@when("the governed policy desk queues 4 replies and a duplicate of the first reply id")
def step_policy_desk_queues_replies(context):
    for reply_number in (1, 2, 3, 4, 1):
        context.policy_desk.send({"source": "email", "id": str(reply_number)})
    assert context.policy_desk.wait_until_idle()


@when('an event from source "{source}" with kind "{kind}" arrives at the governed policy desk')
def step_policy_desk_receives_event(context, source, kind):
    context.policy_desk.send({"source": source, "kind": kind, "id": "w-1"})
    assert context.policy_desk.wait_until_idle()


@when("the governed policy desk dispatches every queued reply one minute apart")
def step_policy_desk_dispatches(context):
    for _ in range(6):
        context.policy_desk.outbox_dispatcher.dispatch_due_messages()
        context.policy_desk_clock.advance(61)
    assert context.policy_desk.wait_until_idle()
    context.policy_desk.stop()


@then('the governed policy desk delivered replies "{expected_ids}"')
def step_policy_desk_delivered(context, expected_ids):
    delivered_ids = [message["id"] for message in context.policy_desk_delivered]
    assert delivered_ids == expected_ids.split(", "), delivered_ids


@then("the governed policy desk delivered no replies")
def step_policy_desk_delivered_nothing(context):
    assert context.policy_desk_delivered == [], context.policy_desk_delivered


@then('the governed policy desk archived the reply "{message_id}" as denied by rule "{rule_id}"')
def step_policy_desk_archived_denial(context, message_id, rule_id):
    denied_messages = [
        archived
        for archived in context.policy_desk.outbox_dispatcher.outbox.archived()
        if archived.get("status") == "denied" and archived["id"] == message_id
    ]
    assert len(denied_messages) == 1, denied_messages
    assert denied_messages[0]["denying_rule_id"] == rule_id
    assert rule_id in denied_messages[0]["denial_reason"]


@then('a governed policy desk rule saw a "{kind}" event from source "{source}" for "{message_id}"')
def step_policy_desk_rule_saw_denial(context, kind, source, message_id):
    state = context.policy_desk_storage.get_state("policy-desk")
    assert source == "outbox"
    assert state["denials"] == [f"{kind}:{message_id}"], state


@then('the governed policy desk recorded event.receive with source "{source}" and kind "{kind}"')
def step_policy_desk_recorded_event_receive(context, source, kind):
    receive_records = [
        record
        for record in context.policy_desk_storage.load_policy_events("policy-desk")
        if record.get("action_name") == "event.receive" and record["kind"] == "response"
    ]
    assert (source, kind) in [(r["input"]["source"], r["input"]["kind"]) for r in receive_records]


@given("a Dogwood policy that allows one digest timer firing per hour")
def step_timer_policy(context):
    context.timer_clock = SimulatedWallClock()
    context.timer_gate = ReactivePolicyGate(prune_interval_seconds=3600)
    context.timer_gate.attach(
        LayeredPolicyDecisionPoint(
            [
                (
                    "author",
                    decision_point_over(BASELINE_PERMIT + ONE_DIGEST_PER_HOUR, context.timer_clock),
                )
            ]
        )
    )


@when("the digest timer asks to fire twice within the hour")
def step_timer_fires_twice(context):
    context.timer_firings = []
    for _ in range(2):
        context.timer_firings.append(context.timer_gate.authorize_timer_firing("digest", "timer"))
        context.timer_clock.current_seconds += 120
    context.timer_gate.stop_pruning()


@then("the first digest firing is allowed")
def step_first_firing_allowed(context):
    assert context.timer_firings[0].allowed


@then('the second digest firing is denied by rule "{rule_id}"')
def step_second_firing_denied(context, rule_id):
    assert not context.timer_firings[1].allowed
    assert context.timer_firings[1].denying_rule_id == rule_id


@given("author and operator Dogwood policies whose longest temporal window is 24h")
def step_two_layer_pruning_policies(context):
    context.pruning_clock = SimulatedWallClock()
    context.pruning_storage = MemoryStorage()
    context.pruning_layers = []
    context.pruned_layers = []
    for target_list in (context.pruning_layers, context.pruned_layers):
        author_point = decision_point_over(
            BASELINE_PERMIT + AUTHOR_LAYER_POLICY, context.pruning_clock, "author"
        )
        operator_point = decision_point_over(
            BASELINE_PERMIT + OPERATOR_LAYER_POLICY, context.pruning_clock, "operator"
        )
        target_list.extend([("operator", operator_point), ("author", author_point)])
    context.pruned_journal = PolicyHistoryJournal(
        context.pruning_storage, "procedure", "run", whole_seconds_clock=context.pruning_clock
    )
    context.pruned_layered_point = LayeredPolicyDecisionPoint(
        context.pruned_layers, policy_history_journal=context.pruned_journal
    )
    context.full_layered_point = LayeredPolicyDecisionPoint(context.pruning_layers)


@when("{event_count:d} randomized policy events occur over simulated weeks with periodic pruning")
def step_random_events_with_pruning(context, event_count):
    random_source = random.Random(2026)
    context.verdict_mismatches = []
    context.pruned_event_total = 0
    for event_number in range(event_count):
        context.pruning_clock.current_seconds += random_source.choice(SIMULATED_GAPS_IN_SECONDS)
        policy_event = random_policy_event(random_source)
        full_decision = context.full_layered_point.request(policy_event)
        pruned_decision = context.pruned_layered_point.request(policy_event)
        if full_decision.verdict != pruned_decision.verdict:
            context.verdict_mismatches.append(event_number)
        if full_decision.allowed:
            outcome_event = outcome_of(policy_event, random_source)
            context.full_layered_point.record_outcome(outcome_event)
            context.pruned_layered_point.record_outcome(outcome_event)
        if event_number % 100 == 99:
            context.pruned_event_total += prune_policy_history(
                context.pruned_layered_point, context.pruning_clock.current_seconds
            ).pruned_event_count
    context.pruned_event_total += prune_policy_history(
        context.pruned_layered_point, context.pruning_clock.current_seconds
    ).pruned_event_count
    context.simulated_seconds = context.pruning_clock.current_seconds - 1_700_000_000


@then("history older than the longest window plus a safety margin was pruned")
def step_history_was_pruned(context):
    assert context.simulated_seconds > 14 * 86400, context.simulated_seconds
    assert context.pruned_event_total > 0
    cutoff = context.pruning_clock.current_seconds - 86400 - 60
    for _, layer_point in context.pruned_layered_point.layer_decision_points:
        retained_timestamps = [event.timestamp for event in layer_point.recorded_events]
        assert min(retained_timestamps) >= cutoff
    for _, layer_point in context.full_layered_point.layer_decision_points:
        assert len(layer_point.recorded_events) > 5 * len(retained_timestamps)
    stored_timestamps = [
        record["timestamp"]
        for record in context.pruning_storage.load_policy_events("procedure")
        if record["record_type"] == "policy_event"
    ]
    assert stored_timestamps and min(stored_timestamps) >= cutoff


@then("every pruned verdict matches an unpruned authorizer")
def step_verdicts_match(context):
    assert context.verdict_mismatches == []


@given('a reactive policy whose temporal rule "{rule_id}" has no within window')
def step_unbounded_policy(context, rule_id):
    clock = SimulatedWallClock()
    decision_point = decision_point_over(BASELINE_PERMIT + ONE_DIGEST_PER_HOUR, clock)
    decision_point._temporal_window_analysis = TemporalWindowAnalysis(0.0, (rule_id,))
    context.unbounded_layered_point = LayeredPolicyDecisionPoint([("author", decision_point)])
    context.unbounded_clock = clock


@when("the reactive procedure loads its policy")
def step_reactive_procedure_loads_policy(context):
    class CapturedWarnings(logging.Handler):
        def __init__(self):
            super().__init__(logging.WARNING)
            self.messages = []

        def emit(self, record):
            self.messages.append(record.getMessage())

    captured_warnings = CapturedWarnings()
    policy_logger = logging.getLogger("tactus.policy.policy_history_pruning")
    policy_logger.addHandler(captured_warnings)
    try:
        context.unbounded_gate = ReactivePolicyGate()
        context.unbounded_gate.attach(context.unbounded_layered_point)
    finally:
        policy_logger.removeHandler(captured_warnings)
    context.captured_policy_warnings = captured_warnings.messages
    for decision_number in range(5):
        context.unbounded_clock.current_seconds += 90000
        context.unbounded_layered_point.request(
            PolicyEvent("request", "file.read", "", "File", input_arguments={"path": "p"})
        )


@then('a warning says the history cannot be pruned because of rule "{rule_id}"')
def step_warning_names_rule(context, rule_id):
    assert any(
        "cannot be pruned" in message and rule_id in message
        for message in context.captured_policy_warnings
    ), context.captured_policy_warnings


@then("no policy history is pruned")
def step_nothing_pruned(context):
    pruning_result = prune_policy_history(
        context.unbounded_layered_point, context.unbounded_clock.current_seconds
    )
    assert pruning_result.pruned_event_count == 0
    for _, layer_point in context.unbounded_layered_point.layer_decision_points:
        assert len(layer_point.recorded_events) == 5
