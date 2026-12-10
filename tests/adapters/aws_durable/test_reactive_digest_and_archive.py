import json

from tests.adapters.aws_durable.reactive_support import ReactiveHarness
from tests.adapters.aws_durable.test_reactive_idle_wait import email

DIGEST_DESK = """
Inbox { sources = {"email"}, dedupe_by = "id", when_nothing_matches = "archive" }
Outbox { channels = { email = {} } }

On.timer "digest" {
    every = "1h",
    handle = function(timer)
        local archived = Inbox.archived({since = timer.last_fired})
        Outbox.send { channel = "email", id = "digest-" .. timer.scheduled_for, to = "lead", body = "archived " .. #archived }
    end
}

Procedure { mode = "reactive" }
"""


def test_a_timer_handler_reads_the_archive_kept_in_the_store_since_its_last_firing():
    with ReactiveHarness(DIGEST_DESK) as harness:
        harness.start()
        idle_record = harness.wait_until_idle()
        for index in range(3):
            harness.clock.advance(10)
            harness.forwarder.forward(email(f"u-{index}", subject="Hello"))
            idle_record = harness.wait_until_idle()

        harness.clock.set(idle_record.wake_deadline_epoch_seconds)
        harness.expire_wake_callback(idle_record)
        harness.wait_until_idle()
        harness.forwarder.request_stop()
        result = harness.finish()

    assert result.status.value == "SUCCEEDED", result.error
    assert json.loads(result.result)["fired_timer_count"] == 1
    assert harness.sink.delivered[0]["body"] == "archived 3"
