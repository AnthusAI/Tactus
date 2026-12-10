from tactus.adapters.memory import MemoryStorage
from tactus.policy.durable_policy_history import PolicyHistoryJournal
from tactus.policy.layered_decision_point import LayeredPolicyDecisionPoint
from tactus.reactive.outbox_dispatcher import OutboxDispatcher
from tactus.reactive.policy_gate import ReactivePolicyGate
from tests.policy.policy_pruning_equivalence_support import SimulatedWallClock, decision_point_over

GATE_POLICY = """
@id("baseline")
permit (principal, action, resource);

@id("one_digest_per_hour")
forbid (principal, action == Tactus::Action::"timer.fire", resource)
when temporal {
    formerly within 1h Tactus::Action::"timer.fire"::response{ input.name: context.input.name }
};

@id("silence_alarms_need_a_recent_heartbeat")
forbid (principal, action == Tactus::Action::"timer.fire", resource)
when temporal {
    formerly within 30m Tactus::Action::"event.receive"::response{ input.kind: "maintenance" }
};

@id("two_channel_sends_per_hour")
forbid (principal, action == Tactus::Action::"outbox.send", resource)
when temporal {
    2 <= count for (t: Timepoint). where (
        formerly within 1h (Tactus::Action::"outbox.send"::response{ input.to: "ops@example.com" } && tp(t))
    )
};
"""


def attached_gate(storage=None):
    clock = SimulatedWallClock()
    storage = storage or MemoryStorage()
    layered_point = LayeredPolicyDecisionPoint(
        [("author", decision_point_over(GATE_POLICY, clock))],
        policy_history_journal=PolicyHistoryJournal(
            storage, "procedure", "run", whole_seconds_clock=clock
        ),
    )
    gate = ReactivePolicyGate(prune_interval_seconds=3600)
    gate.attach(layered_point)
    return gate, clock, storage


def test_a_gate_with_no_policy_allows_and_records_nothing():
    gate = ReactivePolicyGate()
    gate.record_event_receipt({"source": "email"})
    assert gate.authorize_timer_firing("digest").allowed
    assert gate.authorize_outbox_dispatch({"channel": "email", "id": "m", "to": "x"}).allowed
    assert not gate.has_policy


def test_timer_firing_is_allowed_then_denied_by_its_own_history_naming_the_rule():
    gate, clock, _ = attached_gate()
    first = gate.authorize_timer_firing("digest", "timer")
    clock.current_seconds += 60
    second = gate.authorize_timer_firing("digest", "timer")
    other_timer = gate.authorize_timer_firing("morning_report", "timer")
    clock.current_seconds += 3600
    after_the_window = gate.authorize_timer_firing("digest", "timer")
    gate.stop_pruning()
    assert first.allowed
    assert not second.allowed
    assert second.denying_rule_id == "one_digest_per_hour"
    assert "one_digest_per_hour" in second.reason
    assert other_timer.allowed
    assert after_the_window.allowed


def test_a_silence_firing_is_decided_with_its_kind():
    gate, clock, _ = attached_gate()
    assert gate.authorize_timer_firing("mail_feed_went_quiet", "silence").allowed
    gate.stop_pruning()


def test_event_receipt_is_recorded_with_source_kind_and_id_for_other_rules_to_read():
    gate, clock, storage = attached_gate()
    gate.record_event_receipt({"source": "email", "kind": "maintenance", "id": "m-1"})
    denied = gate.authorize_timer_firing("anything", "timer")
    gate.stop_pruning()
    assert denied.denying_rule_id == "silence_alarms_need_a_recent_heartbeat"
    receive_records = [
        record
        for record in storage.load_policy_events("procedure")
        if record.get("action_name") == "event.receive"
    ]
    assert {record["kind"] for record in receive_records} == {"request", "response"}
    assert receive_records[0]["input"] == {"source": "email", "kind": "maintenance", "id": "m-1"}


def test_outbox_dispatch_is_decided_and_its_delivery_recorded_by_the_dispatcher():
    gate, clock, storage = attached_gate()
    delivered = []
    dispatcher = OutboxDispatcher(
        authorize_before_dispatch=gate.authorize_outbox_dispatch,
        on_dispatched_send=gate.record_outbox_dispatched,
    )
    dispatcher.configure_channels({"email": {}})
    dispatcher.add_sink(delivered.append)
    for message_number in range(3):
        dispatcher.send(
            {
                "channel": "email",
                "id": f"m-{message_number}",
                "to": "ops@example.com",
                "body": "hello",
                "subject": "s",
            }
        )
        clock.current_seconds += 10
        dispatcher.dispatch_due_messages()
    gate.stop_pruning()
    assert [message["id"] for message in delivered] == ["m-0", "m-1"]
    assert dispatcher.denied_message_count == 1
    archived_denial = [m for m in dispatcher.outbox.archived() if m["status"] == "denied"][0]
    assert archived_denial["denying_rule_id"] == "two_channel_sends_per_hour"
    outbox_records = [
        record
        for record in storage.load_policy_events("procedure")
        if record.get("action_name") == "outbox.send" and record["kind"] == "response"
    ]
    assert outbox_records[0]["input"]["body_length"] == 5
    assert outbox_records[0]["input"]["subject"] == "s"


def test_the_dispatch_hook_runs_after_delivery_and_never_for_a_denied_message():
    seen = []
    dispatcher = OutboxDispatcher(
        authorize_before_dispatch=lambda message: __import__(
            "tactus.reactive.outbox_dispatcher", fromlist=["DispatchAuthorization"]
        ).DispatchAuthorization(allowed=message["id"] != "no"),
        on_dispatched_send=lambda message: seen.append(message["id"]),
    )
    dispatcher.configure_channels({"email": {}})
    for message_id in ("yes", "no"):
        dispatcher.send({"channel": "email", "id": message_id, "to": "a", "body": "b"})
        dispatcher.dispatch_due_messages()
    assert seen == ["yes"]


def test_attaching_a_policy_that_cannot_be_pruned_warns_and_does_not_start_a_pruner(caplog):
    import logging

    from tactus.policy.temporal_window_analysis import TemporalWindowAnalysis

    clock = SimulatedWallClock()
    decision_point = decision_point_over(GATE_POLICY, clock)
    decision_point._temporal_window_analysis = TemporalWindowAnalysis(0.0, ("open_rule",))
    layered_point = LayeredPolicyDecisionPoint([("author", decision_point)])
    gate = ReactivePolicyGate()
    with caplog.at_level(logging.WARNING):
        gate.attach(layered_point)
    assert gate.pruner.pruning_plan.pruning_is_enabled is False
    assert any("open_rule" in record.getMessage() for record in caplog.records)
