"""A reactive inbox's policy history carries over to its next durable execution."""

from pathlib import Path

from tactus.adapters.aws_durable.reactive_policy_carry_over import policy_events_worth_carrying
from tactus.adapters.aws_durable.reactive_store import InMemoryReactiveStore
from tests.adapters.aws_durable.reactive_support import (
    FakeDynamoTable,
    FakeClock,
    ReactiveHarness,
)
from tactus.adapters.aws_durable.reactive_dynamodb_store import DynamoDbReactiveStore

REFUND_DESK_PATH = Path(__file__).resolve().parents[3] / "examples" / "86-reactive-refund-desk.tac"


def refund_email(identifier):
    return {
        "source": "email",
        "id": identifier,
        "subject": "Refund please",
        "from": "ada@example.org",
    }


def send_refund_emails(harness, identifiers):
    for identifier in identifiers:
        harness.forwarder.forward(refund_email(identifier))
        wake_record = harness.wait_until_idle()
        while wake_record.wake_deadline_epoch_seconds is not None and (
            harness.store.queued_outbound_count() > 0
        ):
            harness.clock.set(wake_record.wake_deadline_epoch_seconds)
            harness.expire_wake_callback(wake_record)
            wake_record = harness.wait_until_idle()


def run_one_execution(store, clock, identifiers, **handler_options):
    with ReactiveHarness(
        REFUND_DESK_PATH.read_text(),
        store=store,
        clock=clock,
        procedure_id="refund-desk",
        **handler_options,
    ) as harness:
        harness.start()
        harness.wait_until_idle()
        send_refund_emails(harness, identifiers)
        harness.forwarder.request_stop()
        result = harness.finish()
    assert result.status.value == "SUCCEEDED", result.error
    store.clear_stop_request()
    return harness.sink.delivered


def denied_ids(store):
    return [entry["id"] for entry in store.archived_outbound() if entry["status"] == "denied"]


def test_a_restart_on_the_same_inbox_does_not_reset_a_daily_limit():
    clock = FakeClock()
    store = InMemoryReactiveStore(clock=clock)
    first_delivered = run_one_execution(store, clock, ["m-1", "m-2"])
    assert [message["id"] for message in first_delivered] == [
        "refund-reply-m-1",
        "refund-reply-m-2",
    ]
    assert len(store.load_carried_policy_history()) > 0

    second_delivered = run_one_execution(store, clock, ["m-3", "m-4"])

    assert [message["id"] for message in second_delivered] == ["refund-reply-m-3"]
    assert denied_ids(store) == ["refund-reply-m-4"]


def test_carrying_the_history_over_can_be_turned_off():
    clock = FakeClock()
    store = InMemoryReactiveStore(clock=clock)
    run_one_execution(store, clock, ["m-1", "m-2"], carry_policy_history_across_executions=False)
    assert store.load_carried_policy_history() == []

    second_delivered = run_one_execution(
        store, clock, ["m-3", "m-4"], carry_policy_history_across_executions=False
    )

    assert [message["id"] for message in second_delivered] == [
        "refund-reply-m-3",
        "refund-reply-m-4",
    ]
    assert denied_ids(store) == []


def test_the_dynamodb_store_keeps_the_carried_history():
    store = DynamoDbReactiveStore(FakeDynamoTable(), "desk", clock=FakeClock())
    assert store.load_carried_policy_history() == []
    records = [{"record_type": "policy_event", "timestamp": 5, "action_name": "outbox.send"}]
    store.save_carried_policy_history(records)
    assert store.load_carried_policy_history() == records


def test_only_policy_events_are_carried_and_the_oldest_go_first_over_the_size_limit():
    records = [
        {"record_type": "policy_event", "timestamp": 1000, "body": "x" * 100},
        {"record_type": "policy_fingerprints", "timestamp": 1000},
        {"record_type": "policy_event", "timestamp": 2000, "body": "y" * 100},
    ]
    assert [r["timestamp"] for r in policy_events_worth_carrying(records, None, 0)] == [1000, 2000]
    assert [
        r["timestamp"] for r in policy_events_worth_carrying(records, None, 0, byte_limit=200)
    ] == [2000]
