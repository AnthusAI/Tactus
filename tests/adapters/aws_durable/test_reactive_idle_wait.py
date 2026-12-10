import json

from tests.adapters.aws_durable.reactive_support import ReactiveHarness

ECHO_DESK = """
Inbox { sources = {"email"}, dedupe_by = "id", when_nothing_matches = "archive" }
Outbox { channels = { email = {} } }

On.event "reply" {
    source = "email",
    when = contains_any_ignoring_case("subject", {"refund"}),
    handle = function(event)
        Outbox.send { channel = "email", id = "reply-" .. event.id, to = event.from, body = "ok " .. event.id }
    end
}

Procedure { mode = "reactive" }
"""


def email(identifier, subject="Refund please"):
    return {"source": "email", "id": identifier, "subject": subject, "from": "ada@example.org"}


def test_event_arriving_while_the_execution_is_suspended_wakes_it_and_is_handled():
    with ReactiveHarness(ECHO_DESK) as harness:
        harness.start()
        first_wake = harness.wait_until_idle()
        assert first_wake.wake_deadline_epoch_seconds is None

        harness.forwarder.forward(email("m-1"))
        second_wake = harness.wait_until_idle()

        assert second_wake.callback_id != first_wake.callback_id
        assert [message["id"] for message in harness.sink.delivered] == ["reply-m-1"]
        harness.forwarder.request_stop()
        result = harness.finish()

    assert result.status.value == "SUCCEEDED", result.error
    summary = json.loads(result.result)
    assert summary["handled_event_count"] == 1
    assert summary["stopped"] is True
