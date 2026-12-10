"""Outside-in specifications for On.timer and On.silence on a simulated procedure clock."""

import datetime
import tempfile
import textwrap

from behave import given, then, when

from tactus.adapters.file_storage import FileStorage
from tactus.reactive.running_procedure import RunningReactiveProcedure
from tactus.reactive.simulated_time_inbox import SimulatedTimeInbox
from tactus.validation.validator import TactusValidator, ValidationMode

DIGEST_SOURCE = """
Inbox { sources = {"email"} }
On.timer "morning_digest" {
    every = "1d", at = "08:00", timezone = "America/Los_Angeles",
    handle = function(timer)
        local archived_events = Inbox.archived({since = timer.last_fired})
        State.append("digests", {
            scheduled_for = timer.scheduled_for,
            last_fired = timer.last_fired,
            archived_count = #archived_events,
        })
    end
}
Procedure { mode = "reactive" }
"""

SILENCE_SOURCE = """
Inbox { sources = {"heartbeat"} }
On.silence "heartbeat_went_quiet" {
    source = "heartbeat",
    after = "15m",
    handle = function(silence) State.append("silences", silence.quiet_for) end
}
Procedure { mode = "reactive" }
"""

MALFORMED_TIMER_SOURCE = """
Inbox { sources = {"email"} }
On.timer "bad_schedule" {
    every = "1d", at = "8am", timezone = "Mars/Base",
    handle = function(timer) end
}
Procedure { mode = "reactive" }
"""


class SimulatedProcedureClock:
    def __init__(self, start_epoch_seconds):
        self.epoch_seconds = start_epoch_seconds

    def __call__(self):
        return self.epoch_seconds

    def move_to(self, epoch_seconds):
        self.epoch_seconds = epoch_seconds


def _epoch_from_utc_text(utc_text):
    return datetime.datetime.fromisoformat(utc_text.replace("Z", "+00:00")).timestamp()


def _start_simulated_run(context, source, start_utc_text, storage_backend=None, run_name=None):
    clock = SimulatedProcedureClock(_epoch_from_utc_text(start_utc_text))
    inbox = SimulatedTimeInbox(clock.move_to, clock)
    options = {"run_name": run_name} if run_name else {}
    running = RunningReactiveProcedure(
        source=textwrap.dedent(source).strip(),
        procedure_id="timer-bdd",
        procedure_clock=clock,
        reactive_inbox=inbox,
        **({"storage_backend": storage_backend} if storage_backend else {}),
        **options,
    ).start()
    assert inbox.wait_until_loop_is_idle()
    context.simulated_clock = clock
    context.simulated_inbox = inbox
    context.simulated_running = running
    return running


def _advance(context, seconds):
    context.simulated_inbox.grant_simulated_seconds(seconds)
    assert context.simulated_inbox.wait_until_loop_is_idle()


def _send(context, event):
    context.simulated_running.send(event)
    assert context.simulated_inbox.wait_until_loop_is_idle()


@given(
    "a simulated-clock reactive procedure with a daily 08:00 America/Los_Angeles digest timer "
    "started at {start_utc_text}"
)
def step_simulated_digest_procedure(context, start_utc_text):
    _start_simulated_run(context, DIGEST_SOURCE, start_utc_text)


@given("two unmatched emails arrive one simulated minute after the start")
def step_two_unmatched_emails(context):
    _advance(context, 60)
    _send(context, {"source": "email", "id": "m-1", "subject": "hello"})
    _send(context, {"source": "email", "id": "m-2", "subject": "hello again"})


@when("the simulated procedure clock advances to 2026-05-05T08:00:00 America/Los_Angeles")
def step_advance_to_next_morning(context):
    target = datetime.datetime(
        2026, 5, 5, 8, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=-7))
    ).timestamp()
    _advance(context, target - context.simulated_clock())
    context.simulated_final_result = context.simulated_running.stop()


@then('the digest timer handler fired once with scheduled_for "{scheduled_for}"')
def step_digest_fired_once(context, scheduled_for):
    digests = context.simulated_final_result["state"]["digests"]
    assert len(digests) == 1, len(digests)
    assert digests[0]["scheduled_for"] == scheduled_for


@then(
    'the digest handler read {archived_count:d} archived events since its last_fired of "{last_fired}"'
)
def step_digest_read_archive(context, archived_count, last_fired):
    digest = context.simulated_final_result["state"]["digests"][0]
    assert digest["last_fired"] == last_fired
    assert digest["archived_count"] == archived_count


@given(
    "a simulated-clock reactive procedure with a 15 minute heartbeat silence rule "
    "started at {start_utc_text}"
)
def step_simulated_silence_procedure(context, start_utc_text):
    _start_simulated_run(context, SILENCE_SOURCE, start_utc_text)


@when("a heartbeat event arrives every 10 simulated minutes for {beat_count:d} beats")
def step_regular_heartbeats(context, beat_count):
    for beat_number in range(beat_count):
        _advance(context, 600)
        _send(context, {"source": "heartbeat", "id": f"beat-{beat_number}"})
    context.simulated_final_result = context.simulated_running.stop()


@then("the heartbeat silence handler has not fired")
def step_silence_not_fired(context):
    assert "silences" not in context.simulated_final_result["state"]


@when("a heartbeat event arrives after {minutes:d} simulated minutes")
def step_single_heartbeat(context, minutes):
    _advance(context, minutes * 60)
    _send(context, {"source": "heartbeat", "id": "beat-1"})


@when("{minutes:d} simulated minutes pass without another heartbeat")
def step_quiet_minutes_pass(context, minutes):
    _advance(context, minutes * 60 + 1)
    context.simulated_final_result = context.simulated_running.stop()


@then('the heartbeat silence handler fired once with quiet_for "{quiet_for}"')
def step_silence_fired_once(context, quiet_for):
    silences = context.simulated_final_result["state"]["silences"]
    assert list(silences) == [quiet_for]


@given(
    'a reactive procedure file with an On.timer rule using at = "8am" and timezone = "Mars/Base"'
)
def step_malformed_timer_file(context):
    context.timer_source_under_validation = textwrap.dedent(MALFORMED_TIMER_SOURCE).strip()


@when("the timer procedure file is validated for schedule problems")
def step_validate_timer_file(context):
    context.timer_validation = TactusValidator().validate(
        context.timer_source_under_validation, ValidationMode.FULL
    )


@then("the schedule validation errors mention an invalid at and an unknown time zone")
def step_schedule_errors(context):
    messages = " | ".join(error.message for error in context.timer_validation.errors)
    assert not context.timer_validation.valid
    assert "invalid at" in messages, messages
    assert "Unknown time zone" in messages, messages


@given(
    "a disk-backed simulated-clock digest procedure that fired its 08:00 digest before being stopped"
)
def step_disk_backed_digest(context):
    context.timer_storage_directory = tempfile.mkdtemp(prefix="tactus-timer-bdd-")
    context.timer_storage = FileStorage(storage_dir=context.timer_storage_directory)
    _start_simulated_run(
        context,
        DIGEST_SOURCE,
        "2026-05-04T20:00:00Z",
        storage_backend=context.timer_storage,
        run_name="digest-desk",
    )
    _advance(context, 19 * 3600)
    first_result = context.simulated_running.stop()
    assert len(first_result["state"]["digests"]) == 1
    context.first_digest_fired_at = context.simulated_clock()


@when(
    "the digest procedure is restarted one simulated hour later and a further simulated day passes"
)
def step_restart_digest(context):
    restart_start = datetime.datetime.fromtimestamp(
        context.first_digest_fired_at + 3600, datetime.timezone.utc
    ).isoformat()
    _start_simulated_run(
        context,
        DIGEST_SOURCE,
        restart_start,
        storage_backend=context.timer_storage,
        run_name="digest-desk",
    )
    _advance(context, 24 * 3600)
    context.simulated_final_result = context.simulated_running.stop()


@then("the restarted run fired only the next day's digest with the earlier firing as last_fired")
def step_restart_result(context):
    digests = context.simulated_final_result["state"]["digests"]
    assert [digest["scheduled_for"] for digest in digests] == ["2026-05-06T08:00:00-07:00"]
    assert digests[0]["last_fired"] == "2026-05-05T15:00:00+00:00"
