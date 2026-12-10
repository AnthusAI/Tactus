import pytest

from tactus.adapters.aws_durable import (
    DynamoDbReactiveStore,
    InMemoryReactiveStore,
    WakeCallbackRecord,
)
from tactus.adapters.aws_durable.reactive_inbox import (
    DurableInbox,
    StoreBackedOutbox,
    dedupe_key_for_event,
)
from tests.adapters.aws_durable.reactive_support import FakeClock, FakeDynamoTable


def build_in_memory_store():
    return InMemoryReactiveStore(archived_event_capacity=3, archived_message_capacity=3)


def build_dynamo_store():
    return DynamoDbReactiveStore(
        FakeDynamoTable(),
        "desk",
        archived_event_capacity=3,
        archived_message_capacity=3,
        clock=FakeClock(),
    )


@pytest.fixture(params=[build_in_memory_store, build_dynamo_store], ids=["memory", "dynamodb"])
def store(request):
    return request.param()


def message(identifier, channel="email"):
    return {"channel": channel, "id": identifier, "to": "ada@example.org", "body": "hi"}


def test_put_is_idempotent_by_dedupe_key_and_claims_in_arrival_order(store):
    assert store.put_event({"source": "email", "id": "a"}, "str:a") is True
    assert store.put_event({"source": "email", "id": "a"}, "str:a") is False
    assert store.put_event({"source": "email", "id": "b"}, "str:b") is True
    assert store.put_event({"source": "email"}, None) is True
    assert store.put_event({"source": "email"}, None) is True
    assert store.pending_event_count() == 4

    claimed = store.claim_next_event()
    assert claimed.event["id"] == "a"
    assert store.claim_next_event().sequence == claimed.sequence
    store.mark_event_done(claimed.sequence)
    assert store.claim_next_event().event["id"] == "b"


def test_a_done_event_is_still_remembered_as_a_duplicate(store):
    store.put_event({"source": "email", "id": "a"}, "str:a")
    store.mark_event_done(store.claim_next_event().sequence)

    assert store.put_event({"source": "email", "id": "a"}, "str:a") is False
    assert store.claim_next_event() is None


def test_archive_is_bounded_filtered_and_stamped(store):
    for index in range(5):
        store.archive_event(
            {"source": "email" if index % 2 else "chat", "id": index}, 100.0 + index
        )

    kept_ids = [event["id"] for event in store.archived_events(None, None)]
    assert kept_ids == [2, 3, 4]
    assert [event["id"] for event in store.archived_events(102.5, None)] == [3, 4]
    assert [event["id"] for event in store.archived_events(None, "email")] == [3]
    assert "archived_at" in store.archived_events(None, None)[0]


def test_wake_callback_is_replaced_and_cleared_only_by_its_own_id(store):
    assert store.read_wake_callback() is None
    first = WakeCallbackRecord("cb-1", 10.0, None)
    second = WakeCallbackRecord("cb-2", 20.0, 500.0)

    store.register_wake_callback(first)
    store.register_wake_callback(second)
    store.clear_wake_callback("cb-1")

    assert store.read_wake_callback() == second
    store.clear_wake_callback("cb-2")
    assert store.read_wake_callback() is None


def test_timer_cursor_and_stop_flag_round_trip_with_float_precision(store):
    assert store.load_timer_cursor("digest") is None
    store.save_timer_cursor("digest", {"last_fired": 1800000000.25, "last_scheduled_for": 1.5})
    assert store.load_timer_cursor("digest") == {
        "last_fired": 1800000000.25,
        "last_scheduled_for": 1.5,
    }
    assert store.is_stop_requested() is False
    store.request_stop()
    assert store.is_stop_requested() is True
    store.clear_stop_request()
    assert store.is_stop_requested() is False


def test_outbound_queue_is_per_channel_fifo_idempotent_and_bounded(store):
    assert store.enqueue_outbound(message("m-1")) is True
    assert store.enqueue_outbound(message("m-1")) is False
    assert store.enqueue_outbound(message("m-2")) is True
    assert store.enqueue_outbound(message("s-1", channel="sms")) is True
    assert sorted(store.outbound_channels_with_queued_messages()) == ["email", "sms"]
    assert store.queued_outbound_count() == 3

    head = store.outbound_head_of_channel("email")
    assert head["id"] == "m-1"
    store.settle_outbound(head, {**head, "status": "dispatched", "settled_at_epoch_seconds": 50.0})
    assert store.outbound_head_of_channel("email")["id"] == "m-2"
    assert store.last_outbound_dispatch_time("email") == 50.0
    assert store.last_outbound_dispatch_time("sms") is None

    for index in range(4):
        denied = message(f"d-{index}", channel="sms")
        store.enqueue_outbound(denied)
    for _ in range(5):
        head = store.outbound_head_of_channel("sms")
        store.settle_outbound(head, {**head, "status": "denied", "settled_at_epoch_seconds": 60.0})
    assert len(store.archived_outbound()) == 3
    assert store.enqueue_outbound(message("m-1")) is False


def test_durable_inbox_and_outbox_adapters_follow_the_local_protocols(store):
    clock = FakeClock(500.0)
    inbox = DurableInbox(store, clock=clock, dedupe_by="id")
    assert inbox.put({"source": "email", "id": "a"}) is True
    assert inbox.put({"source": "email", "id": "a"}) is False
    claimed_event = inbox.next(timeout_seconds=None)
    assert claimed_event["id"] == "a"
    inbox.archive(claimed_event)
    inbox.done(claimed_event)
    assert inbox.next(timeout_seconds=5) is None
    assert inbox.pending_event_count() == 0
    assert inbox.archived(since=499, source="email")[0]["archived_at"].startswith("1970-01-01")
    assert inbox.archived(since=501) == []

    outbox = StoreBackedOutbox(store)
    assert outbox.enqueue(message("m-1")) is True
    outbox.record_denied(outbox.head_of_channel("email"), "rule-1", "too many", 5.0)
    assert outbox.archived()[0]["denying_rule_id"] == "rule-1"
    assert outbox.queued_message_count() == 0


def test_dedupe_key_matches_the_local_inbox_format():
    assert dedupe_key_for_event({"id": "a"}, "id") == "str:a"
    assert dedupe_key_for_event({"id": 7}, "id") == "int:7"
    assert dedupe_key_for_event({}, "id") is None
    assert dedupe_key_for_event({"id": "a"}, None) is None


def test_dynamodb_store_deletes_the_leftover_of_a_crashed_put_after_the_grace_period():
    clock = FakeClock()
    table = FakeDynamoTable()
    store = DynamoDbReactiveStore(table, "desk", clock=clock, orphan_grace_seconds=300)
    table.put_item(
        Item={
            "inbox_id": "desk",
            "record_key": "event#00000000000000000007",
            "event_json": '{"source": "email", "id": "ghost"}',
            "dedupe_key": "str:ghost",
            "stored_at": repr(clock()),
        }
    )
    assert store.claim_next_event() is None
    assert table.get_item(Key={"inbox_id": "desk", "record_key": "event#00000000000000000007"})
    clock.advance(301)
    assert store.claim_next_event() is None
    assert (
        table.get_item(Key={"inbox_id": "desk", "record_key": "event#00000000000000000007"}) == {}
    )


def test_dynamodb_store_retry_after_a_crash_between_event_and_marker_creates_one_live_event():
    clock = FakeClock()
    table = FakeDynamoTable()
    store = DynamoDbReactiveStore(table, "desk", clock=clock)
    store.put_event({"source": "email", "id": "x"}, "str:x")
    table.items.pop(("desk", "dedupe#str:x"))

    assert store.put_event({"source": "email", "id": "x"}, "str:x") is True
    claimed = store.claim_next_event()
    assert claimed.event["id"] == "x"
    store.mark_event_done(claimed.sequence)
    assert store.claim_next_event() is None


def test_dynamodb_store_pages_through_long_queues():
    store = DynamoDbReactiveStore(FakeDynamoTable(), "desk")
    for index in range(60):
        store.put_event({"source": "email", "id": index}, f"int:{index}")
    assert store.pending_event_count() == 60
    seen = []
    while (claimed := store.claim_next_event()) is not None:
        seen.append(claimed.event["id"])
        store.mark_event_done(claimed.sequence)
    assert seen == list(range(60))
