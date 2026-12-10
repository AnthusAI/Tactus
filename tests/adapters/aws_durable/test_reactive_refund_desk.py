import json
from pathlib import Path

from tests.adapters.aws_durable.reactive_support import ReactiveHarness

REFUND_DESK_PATH = Path(__file__).resolve().parents[3] / "examples" / "86-reactive-refund-desk.tac"


def refund_email(identifier):
    return {
        "source": "email",
        "id": identifier,
        "subject": "Refund please",
        "from": "ada@example.org",
    }


def push_clock_to_deadline_and_time_out(harness, wake_record):
    harness.clock.set(wake_record.wake_deadline_epoch_seconds)
    harness.expire_wake_callback(wake_record)


def test_the_unchanged_refund_desk_runs_durably_with_paced_sends_and_a_dispatch_time_denial():
    refund_desk_source = REFUND_DESK_PATH.read_text()
    with ReactiveHarness(refund_desk_source, procedure_id="refund-desk") as harness:
        start_time = harness.clock()
        harness.start()
        harness.wait_until_idle()

        harness.forwarder.forward(refund_email("m-1"))
        harness.wait_until_idle()
        assert [message["id"] for message in harness.sink.delivered] == ["refund-reply-m-1"]

        for identifier, minutes_after_start in (("m-2", 1), ("m-3", 2)):
            harness.forwarder.forward(refund_email(identifier))
            paced_wake = harness.wait_until_idle()
            assert paced_wake.wake_deadline_epoch_seconds == start_time + 60 * minutes_after_start
            push_clock_to_deadline_and_time_out(harness, paced_wake)
            harness.wait_until_idle()

        harness.forwarder.forward(refund_email("m-4"))
        fourth_wake = harness.wait_until_idle()
        push_clock_to_deadline_and_time_out(harness, fourth_wake)
        harness.wait_until_idle()
        harness.forwarder.request_stop()
        result = harness.finish()

    assert result.status.value == "SUCCEEDED", result.error
    assert [message["id"] for message in harness.sink.delivered] == [
        "refund-reply-m-1",
        "refund-reply-m-2",
        "refund-reply-m-3",
    ]
    denied_entries = [
        entry for entry in harness.store.archived_outbound() if entry["status"] == "denied"
    ]
    assert [entry["id"] for entry in denied_entries] == ["refund-reply-m-4"]
    assert denied_entries[0]["denying_rule_id"] == "three_outbound_messages_per_day"
    denial_events = [
        event
        for event in harness.store.archived_events(None, None)
        if event.get("kind") == "send_denied"
    ]
    assert [event["message_id"] for event in denial_events] == ["refund-reply-m-4"]
    assert harness.store.queued_outbound_count() == 0
    summary = json.loads(result.result)
    assert summary["handled_event_count"] == 5
    assert summary["unmatched_event_count"] == 1


def test_urgent_escalation_stops_the_standard_reply_and_nothing_unapproved_leaves():
    refund_desk_source = REFUND_DESK_PATH.read_text()
    with ReactiveHarness(refund_desk_source, procedure_id="refund-desk") as harness:
        harness.start()
        harness.wait_until_idle()
        harness.forwarder.forward(
            {
                "source": "email",
                "id": "m-9",
                "subject": "URGENT refund or my lawyer calls",
                "from": "angry@elsewhere.org",
            }
        )
        harness.wait_until_idle()
        harness.forwarder.request_stop()
        harness.finish()

    assert [message["id"] for message in harness.sink.delivered] == ["escalation-m-9"]
