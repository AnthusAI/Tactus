"""Helpers for driving reactive timer and silence rules on a simulated clock."""

import datetime
import textwrap

from tactus.adapters.memory import MemoryStorage
from tactus.reactive.running_procedure import RunningReactiveProcedure
from tactus.reactive.simulated_time_inbox import SimulatedTimeInbox
from tests.reactive.fake_clock import ManualClock

LOS_ANGELES_MORNING_START = datetime.datetime(
    2026, 5, 4, 6, 0, tzinfo=datetime.timezone.utc
).timestamp()

DAILY_DIGEST_SOURCE = """
Inbox { sources = {"email"} }

On.timer "morning_digest" {
    every = "1d", at = "08:00", timezone = "America/Los_Angeles",
    handle = function(timer)
        local archived_since_last_digest = Inbox.archived({since = timer.last_fired})
        State.append("digests", {
            scheduled_for = timer.scheduled_for,
            last_fired = timer.last_fired,
            fired_at = timer.fired_at,
            archived_count = #archived_since_last_digest,
        })
    end
}

Procedure { mode = "reactive" }
"""

HEARTBEAT_SILENCE_SOURCE = """
Inbox { sources = {"heartbeat", "email"} }

On.silence "mail_feed_went_quiet" {
    source = "heartbeat",
    after = "15m",
    handle = function(silence)
        State.append("silences", {quiet_for = silence.quiet_for, scheduled_for = silence.scheduled_for})
    end
}

Procedure { mode = "reactive" }
"""


class SimulatedRun:
    """A running reactive procedure whose clock and inbox are under the test's control."""

    def __init__(self, source, start_epoch_seconds, storage_backend=None, **options):
        self.clock = ManualClock(start_epoch_seconds)
        self.inbox = SimulatedTimeInbox(self.clock.move_to, self.clock)
        self.running = RunningReactiveProcedure(
            source=textwrap.dedent(source).strip(),
            procedure_id="timer-feature",
            storage_backend=storage_backend or MemoryStorage(),
            procedure_clock=self.clock,
            reactive_inbox=self.inbox,
            **options,
        )

    def start(self):
        self.running.start()
        assert self.inbox_is_waiting()
        return self

    def inbox_is_waiting(self):
        return self.inbox.wait_until_loop_is_idle()

    def advance(self, seconds):
        self.inbox.grant_simulated_seconds(seconds)
        assert self.inbox.wait_until_loop_is_idle()

    def send(self, event):
        accepted = self.running.send(event)
        assert self.inbox.wait_until_loop_is_idle()
        return accepted

    def stop(self):
        return self.running.stop()
