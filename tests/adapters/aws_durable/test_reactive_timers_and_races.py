import json

from tests.adapters.aws_durable.reactive_support import ReactiveHarness
from tests.adapters.aws_durable.test_reactive_idle_wait import ECHO_DESK, email

HOURLY_TIMER_PROCEDURE = """
Inbox { sources = {"heartbeat"} }
Outbox { channels = { ops = {} } }

On.timer "hourly" {
    every = "1h",
    handle = function(timer)
        Outbox.send { channel = "ops", id = "tick-" .. timer.scheduled_for, to = "ops", body = "tick " .. timer.last_fired }
    end
}

Procedure { mode = "reactive" }
"""

SILENCE_PROCEDURE = """
Inbox { sources = {"heartbeat"}, dedupe_by = "id" }
Outbox { channels = { ops = {} } }

On.silence "feed_quiet" {
    source = "heartbeat",
    after = "15m",
    handle = function(silence)
        Outbox.send { channel = "ops", id = "quiet-" .. silence.scheduled_for, to = "ops", body = "quiet for " .. silence.quiet_for }
    end
}

Procedure { mode = "reactive" }
"""


def scripted_idle_actions(harness, actions):
    registration_count = {"value": 0}

    def on_registration(record):
        index = registration_count["value"]
        registration_count["value"] += 1
        if index < len(actions):
            actions[index](record)
        else:
            harness.store.request_stop()

    harness.store.wake_registration_listeners.append(on_registration)
    return registration_count


def test_timer_deadline_becomes_the_wake_deadline_and_the_timeout_fires_the_timer():
    with ReactiveHarness(HOURLY_TIMER_PROCEDURE) as harness:
        start_time = harness.clock()
        harness.start()
        idle_record = harness.wait_until_idle()
        assert idle_record.wake_deadline_epoch_seconds == start_time + 3600

        harness.clock.set(idle_record.wake_deadline_epoch_seconds)
        harness.expire_wake_callback(idle_record)
        harness.wait_until_idle()
        harness.forwarder.request_stop()
        result = harness.finish()

    assert result.status.value == "SUCCEEDED", result.error
    assert json.loads(result.result)["fired_timer_count"] == 1
    assert harness.sink.delivered[0]["id"].startswith("tick-")
    assert harness.store.load_timer_cursor("hourly")["last_fired"] == start_time + 3600


def test_idle_callback_is_created_with_a_timeout_equal_to_the_time_to_the_deadline():
    with ReactiveHarness(HOURLY_TIMER_PROCEDURE) as harness:
        harness.start()
        harness.wait_until_idle()
        harness.settle()
        callback_timeouts = [
            callback_options.timeout_seconds for callback_options in harness.callback_options_seen()
        ]
        harness.forwarder.request_stop()
        harness.finish()

    assert callback_timeouts == [3600]


def test_a_real_callback_timeout_fires_a_short_timer_without_any_outside_help():
    short_timer_procedure = HOURLY_TIMER_PROCEDURE.replace('every = "1h"', 'every = "2s"')
    with ReactiveHarness(short_timer_procedure) as harness:
        harness.start()
        idle_record = harness.wait_until_idle()
        harness.clock.set(idle_record.wake_deadline_epoch_seconds)
        harness.wait_until_idle(timeout_seconds=15)
        harness.forwarder.request_stop()
        result = harness.finish()

    assert result.status.value == "SUCCEEDED", result.error
    assert json.loads(result.result)["fired_timer_count"] == 1


def test_timer_cursor_survives_into_a_successor_execution():
    with ReactiveHarness(HOURLY_TIMER_PROCEDURE) as first_harness:
        first_harness.start()
        idle_record = first_harness.wait_until_idle()
        first_harness.clock.set(idle_record.wake_deadline_epoch_seconds)
        first_harness.expire_wake_callback(idle_record)
        first_harness.wait_until_idle()
        first_harness.forwarder.request_stop()
        first_harness.finish()
    fired_at = first_harness.store.load_timer_cursor("hourly")["last_fired"]

    with ReactiveHarness(
        HOURLY_TIMER_PROCEDURE, store=first_harness.store, clock=first_harness.clock
    ) as successor:
        first_harness.store.clear_stop_request()
        successor.start()
        successor_idle = successor.wait_until_idle()
        successor.forwarder.request_stop()
        successor.finish()

    assert successor_idle.wake_deadline_epoch_seconds == fired_at + 3600


def test_silence_rule_fires_after_the_quiet_window_and_restarts_on_each_event():
    with ReactiveHarness(SILENCE_PROCEDURE) as harness:
        harness.start()
        harness.wait_until_idle()
        harness.clock.advance(60)
        harness.forwarder.forward({"source": "heartbeat", "id": "h-1"})
        second_idle = harness.wait_until_idle()
        assert second_idle.wake_deadline_epoch_seconds == harness.clock() + 900

        harness.clock.set(second_idle.wake_deadline_epoch_seconds)
        harness.expire_wake_callback(second_idle)
        harness.wait_until_idle()
        harness.forwarder.request_stop()
        result = harness.finish()

    assert result.status.value == "SUCCEEDED", result.error
    summary = json.loads(result.result)
    assert summary["fired_silence_count"] == 1
    assert summary["handled_event_count"] == 1
    assert harness.sink.delivered[0]["body"] == "quiet for 15m"


def test_event_arriving_in_the_race_window_after_callback_creation_is_never_missed():
    with ReactiveHarness(ECHO_DESK) as harness:
        scripted_idle_actions(
            harness,
            [lambda record: harness.store.put_event(email("m-race"), "str:m-race")],
        )
        harness.start()
        result = harness.finish()

    assert result.status.value == "SUCCEEDED", result.error
    assert json.loads(result.result)["handled_event_count"] == 1
    assert [message["id"] for message in harness.sink.delivered] == ["reply-m-race"]


def test_event_arriving_in_the_race_window_through_the_forwarder_wakes_a_callback_nobody_awaits():
    with ReactiveHarness(ECHO_DESK) as harness:
        scripted_idle_actions(harness, [lambda record: harness.forwarder.forward(email("m-fwd"))])
        harness.start()
        result = harness.finish()

    assert result.status.value == "SUCCEEDED", result.error
    assert json.loads(result.result)["handled_event_count"] == 1
    assert len(harness.lambda_client.completed) == 1


def test_every_idle_cycle_registers_a_fresh_callback_id():
    with ReactiveHarness(ECHO_DESK) as harness:
        harness.start()
        seen_callback_ids = [harness.wait_until_idle().callback_id]
        for index in range(3):
            harness.forwarder.forward(email(f"m-{index}"))
            seen_callback_ids.append(harness.wait_until_idle().callback_id)
        harness.forwarder.request_stop()
        result = harness.finish()

    assert result.status.value == "SUCCEEDED", result.error
    assert len(set(seen_callback_ids)) == len(seen_callback_ids) == 4
    assert json.loads(result.result)["handled_event_count"] == 3


def test_duplicate_events_are_handled_once_even_when_delivered_from_two_front_doors():
    with ReactiveHarness(ECHO_DESK) as harness:
        harness.start()
        harness.wait_until_idle()
        first = harness.forwarder.forward(email("m-dup"))
        second = harness.forwarder.forward(email("m-dup"))
        harness.wait_until_idle()
        harness.forwarder.request_stop()
        result = harness.finish()

    assert first.stored is True and second.stored is False
    assert json.loads(result.result)["handled_event_count"] == 1
    assert [message["id"] for message in harness.sink.delivered] == ["reply-m-dup"]


def test_unmatched_events_are_archived_in_the_store_and_the_archive_is_bounded():
    with ReactiveHarness(ECHO_DESK) as harness:
        harness.store._archived_entries = type(harness.store._archived_entries)(maxlen=2)
        harness.start()
        harness.wait_until_idle()
        for index in range(4):
            harness.forwarder.forward(email(f"u-{index}", subject="Hello"))
            harness.wait_until_idle()
        harness.forwarder.request_stop()
        result = harness.finish()

    summary = json.loads(result.result)
    assert summary["unmatched_event_count"] == 4
    archived_ids = [event["id"] for event in harness.store.archived_events(None, None)]
    assert archived_ids == ["u-2", "u-3"]
