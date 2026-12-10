import datetime

from tactus.adapters.file_storage import FileStorage
from tactus.reactive.timer_fire_hook import TimerFireAuthorization
from tests.reactive.timer_test_support import (
    DAILY_DIGEST_SOURCE,
    HEARTBEAT_SILENCE_SOURCE,
    LOS_ANGELES_MORNING_START,
    SimulatedRun,
)

ONE_HOUR = 3600
FIFTEEN_MINUTES = 900


def utc_epoch(year, month, day, hour, minute):
    return datetime.datetime(
        year, month, day, hour, minute, tzinfo=datetime.timezone.utc
    ).timestamp()


def test_interval_timer_fires_once_per_interval_with_the_previous_firing_as_last_fired():
    source = """
Inbox { sources = {"email"} }
On.timer "every_fifteen" {
    every = "15m",
    handle = function(timer) State.append("fires", timer.last_fired .. "|" .. timer.scheduled_for) end
}
Procedure { mode = "reactive" }
"""
    run = SimulatedRun(source, utc_epoch(2026, 5, 4, 10, 0)).start()
    run.advance(FIFTEEN_MINUTES * 2 + 60)
    final_result = run.stop()
    assert final_result["state"]["fires"] == [
        "2026-05-04T10:00:00+00:00|2026-05-04T10:15:00+00:00",
        "2026-05-04T10:15:00+00:00|2026-05-04T10:30:00+00:00",
    ]
    assert final_result["result"]["fired_timer_count"] == 2


def test_nothing_fires_before_the_first_deadline():
    run = SimulatedRun(DAILY_DIGEST_SOURCE, LOS_ANGELES_MORNING_START).start()
    run.advance(60)
    assert "digests" not in run.stop()["state"]


def test_daily_digest_fires_at_local_eight_and_reads_events_archived_since_last_fired():
    start = utc_epoch(2026, 5, 4, 20, 0)
    run = SimulatedRun(DAILY_DIGEST_SOURCE, start).start()
    run.advance(60)
    run.send({"source": "email", "id": "1", "subject": "hello"})
    run.send({"source": "email", "id": "2", "subject": "hello again"})
    run.advance(19 * ONE_HOUR - 60)
    final_result = run.stop()
    [digest] = final_result["state"]["digests"]
    assert digest["scheduled_for"] == "2026-05-05T08:00:00-07:00"
    assert digest["fired_at"] == "2026-05-05T15:00:00+00:00"
    assert digest["last_fired"] == "2026-05-04T20:00:00+00:00"
    assert digest["archived_count"] == 2


def test_the_second_digest_only_sees_events_archived_after_the_first():
    start = utc_epoch(2026, 5, 4, 20, 0)
    run = SimulatedRun(DAILY_DIGEST_SOURCE, start).start()
    run.advance(60)
    run.send({"source": "email", "id": "1", "subject": "early"})
    run.advance(19 * ONE_HOUR - 60)
    run.advance(60)
    run.send({"source": "email", "id": "2", "subject": "later"})
    run.advance(24 * ONE_HOUR)
    digests = run.stop()["state"]["digests"]
    assert [digest["archived_count"] for digest in digests] == [1, 1]
    assert digests[1]["last_fired"] == digests[0]["fired_at"]


def test_timer_firing_is_in_the_zone_through_the_spring_forward_change():
    start = utc_epoch(2026, 3, 7, 20, 0)
    run = SimulatedRun(DAILY_DIGEST_SOURCE, start).start()
    run.advance(60 * ONE_HOUR)
    digests = run.stop()["state"]["digests"]
    assert [digest["scheduled_for"] for digest in digests] == [
        "2026-03-08T08:00:00-07:00",
        "2026-03-09T08:00:00-07:00",
    ]


def test_restart_does_not_double_fire_and_keeps_the_digest_cursor(tmp_path):
    storage = FileStorage(storage_dir=str(tmp_path))
    start = utc_epoch(2026, 5, 4, 20, 0)
    first_run = SimulatedRun(DAILY_DIGEST_SOURCE, start, storage_backend=storage, run_name="desk")
    first_run.start()
    first_run.advance(19 * ONE_HOUR)
    assert len(first_run.stop()["state"]["digests"]) == 1

    restart_moment = start + 20 * ONE_HOUR
    second_run = SimulatedRun(
        DAILY_DIGEST_SOURCE, restart_moment, storage_backend=storage, run_name="desk"
    ).start()
    second_run.advance(60)
    assert not second_run.stop()["state"].get("digests")

    third_run = SimulatedRun(
        DAILY_DIGEST_SOURCE, restart_moment + 60, storage_backend=storage, run_name="desk"
    ).start()
    third_run.advance(24 * ONE_HOUR)
    digests = third_run.stop()["state"]["digests"]
    assert digests[-1]["scheduled_for"] == "2026-05-06T08:00:00-07:00"
    assert digests[-1]["last_fired"] == "2026-05-05T15:00:00+00:00"


def test_a_missed_firing_while_stopped_fires_once_on_restart():
    from tactus.reactive.reactive_scheduler import ReactiveScheduler, ReactiveTimerRule
    from tactus.reactive.timer_cursor_store import MemoryTimerCursorStore
    from tactus.reactive.timer_schedule import TimerSchedule

    cursor_store = MemoryTimerCursorStore()
    schedule = TimerSchedule.from_configuration({"every": "1h"})
    cursor_store.save("hourly", {"last_fired": 3600.0, "last_scheduled_for": 3600.0})
    scheduler = ReactiveScheduler(
        timer_rules=[ReactiveTimerRule("hourly", schedule, handle=lambda timer: None)],
        clock=lambda: 3600.0 * 10 + 5,
        cursor_store=cursor_store,
    )
    scheduler.start()
    firing = scheduler.next_due_firing(3600.0 * 10 + 5)
    assert firing.scheduled_for_epoch_seconds == 7200.0
    scheduler.record_firing_complete(firing)
    assert scheduler.next_due_firing(3600.0 * 10 + 5) is None
    assert scheduler.seconds_until_next_deadline(3600.0 * 10 + 5) == 3600.0 - 5


def test_silence_does_not_fire_while_matching_events_keep_arriving():
    run = SimulatedRun(HEARTBEAT_SILENCE_SOURCE, utc_epoch(2026, 5, 4, 10, 0)).start()
    for beat_number in range(6):
        run.advance(600)
        run.send({"source": "heartbeat", "id": f"beat-{beat_number}"})
    assert "silences" not in run.stop()["state"]


def test_silence_fires_once_after_the_window_passes_with_no_matching_event():
    run = SimulatedRun(HEARTBEAT_SILENCE_SOURCE, utc_epoch(2026, 5, 4, 10, 0)).start()
    run.advance(600)
    run.send({"source": "heartbeat", "id": "beat-1"})
    run.advance(FIFTEEN_MINUTES + 600)
    final_result = run.stop()
    [silence_record] = final_result["state"]["silences"]
    assert silence_record["quiet_for"] == "15m"
    assert silence_record["scheduled_for"] == "2026-05-04T10:25:00+00:00"
    assert final_result["result"]["fired_silence_count"] == 1


def test_silence_stays_quiet_after_firing_until_a_matching_event_rearms_it():
    run = SimulatedRun(HEARTBEAT_SILENCE_SOURCE, utc_epoch(2026, 5, 4, 10, 0)).start()
    run.advance(3 * ONE_HOUR)
    run.send({"source": "heartbeat", "id": "back"})
    run.advance(FIFTEEN_MINUTES)
    final_result = run.stop()
    assert len(final_result["state"]["silences"]) == 2


def test_silence_ignores_events_from_other_sources_and_non_matching_when_conditions():
    source = """
Inbox { sources = {"heartbeat", "email"} }
On.silence "quiet" {
    source = "heartbeat",
    after = "15m",
    when = function(event) return event.kind == "ping" end,
    handle = function(silence) State.append("silences", silence.name) end
}
Procedure { mode = "reactive" }
"""
    run = SimulatedRun(source, utc_epoch(2026, 5, 4, 10, 0)).start()
    run.advance(600)
    run.send({"source": "email", "id": "1"})
    run.send({"source": "heartbeat", "id": "2", "kind": "pong"})
    run.advance(400)
    assert run.stop()["state"]["silences"] == ["quiet"]


def test_timer_and_event_handlers_never_run_concurrently_and_share_the_handler_cleanup():
    source = """
Inbox { sources = {"email"} }
On.event "mail" {
    source = "email",
    handle = function(event) State.append("order", "event:" .. event.id) end
}
On.timer "tick" {
    every = "1h",
    handle = function(timer) State.append("order", "timer") end
}
Procedure { mode = "reactive" }
"""
    run = SimulatedRun(source, utc_epoch(2026, 5, 4, 10, 0)).start()
    run.advance(ONE_HOUR)
    run.send({"source": "email", "id": "1"})
    run.advance(ONE_HOUR)
    assert run.stop()["state"]["order"] == ["timer", "event:1", "timer"]


def test_a_failing_timer_handler_is_counted_and_the_timer_keeps_firing():
    source = """
Inbox { sources = {"email"} }
On.timer "flaky" {
    every = "1h",
    handle = function(timer)
        State.append("attempts", timer.name)
        error("digest exploded")
    end
}
Procedure { mode = "reactive" }
"""
    run = SimulatedRun(source, utc_epoch(2026, 5, 4, 10, 0)).start()
    run.advance(2 * ONE_HOUR)
    final_result = run.stop()
    assert len(final_result["state"]["attempts"]) == 2
    assert final_result["result"]["failed_handler_count"] == 2


def test_the_fire_hook_sees_every_firing_and_can_deny_one_without_running_the_handler():
    seen_records = []

    def deny_silences(firing_record):
        seen_records.append((firing_record["kind"], firing_record["rule_name"]))
        return TimerFireAuthorization(allowed=firing_record["kind"] == "timer", reason="no")

    source = """
Inbox { sources = {"heartbeat"} }
On.timer "tick" { every = "1h", handle = function(timer) State.append("ran", "timer") end }
On.silence "quiet" {
    source = "heartbeat", after = "30m",
    handle = function(silence) State.append("ran", "silence") end
}
Procedure { mode = "reactive" }
"""
    run = SimulatedRun(source, utc_epoch(2026, 5, 4, 10, 0), authorize_timer_fire=deny_silences)
    run.start()
    run.advance(ONE_HOUR)
    final_result = run.stop()
    assert seen_records == [("silence", "quiet"), ("timer", "tick")]
    assert final_result["state"]["ran"] == ["timer"]
    assert final_result["result"]["denied_timer_fire_count"] == 1
