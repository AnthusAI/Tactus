import datetime
from zoneinfo import ZoneInfo

import pytest

from tactus.reactive.timer_schedule import (
    TimerSchedule,
    describe_silence_configuration_problems,
    describe_timer_configuration_problems,
    parse_time_of_day,
)

LOS_ANGELES = ZoneInfo("America/Los_Angeles")


def epoch_in_los_angeles(year, month, day, hour, minute):
    return datetime.datetime(year, month, day, hour, minute, tzinfo=LOS_ANGELES).timestamp()


def daily_digest_schedule():
    return TimerSchedule.from_configuration(
        {"every": "1d", "at": "08:00", "timezone": "America/Los_Angeles"}
    )


def test_interval_timer_first_slot_is_one_interval_after_the_start():
    schedule = TimerSchedule.from_configuration({"every": "15m"})
    assert schedule.first_slot_after(1000.0) == 1000.0 + 900.0


def test_interval_timer_skips_missed_intervals_after_a_long_delay():
    schedule = TimerSchedule.from_configuration({"every": "15m"})
    assert schedule.following_slot(900.0, 900.0 + 5 * 900.0 + 10) == 900.0 + 6 * 900.0


def test_interval_timer_following_slot_is_one_interval_later_when_fired_on_time():
    schedule = TimerSchedule.from_configuration({"every": "1h"})
    assert schedule.following_slot(3600.0, 3600.0) == 7200.0


def test_anchored_timer_before_the_time_of_day_fires_later_the_same_day():
    start = epoch_in_los_angeles(2026, 5, 4, 7, 0)
    assert daily_digest_schedule().first_slot_after(start) == epoch_in_los_angeles(2026, 5, 4, 8, 0)


def test_anchored_timer_after_the_time_of_day_fires_the_next_day():
    start = epoch_in_los_angeles(2026, 5, 4, 9, 0)
    assert daily_digest_schedule().first_slot_after(start) == epoch_in_los_angeles(2026, 5, 5, 8, 0)


def test_anchored_timer_stays_at_local_eight_across_the_spring_forward_change():
    previous_slot = epoch_in_los_angeles(2026, 3, 7, 8, 0)
    following = daily_digest_schedule().following_slot(previous_slot, previous_slot)
    assert following == epoch_in_los_angeles(2026, 3, 8, 8, 0)
    assert following - previous_slot == 23 * 3600


def test_anchored_timer_stays_at_local_eight_across_the_fall_back_change():
    previous_slot = epoch_in_los_angeles(2026, 10, 31, 8, 0)
    following = daily_digest_schedule().following_slot(previous_slot, previous_slot)
    assert following == epoch_in_los_angeles(2026, 11, 1, 8, 0)
    assert following - previous_slot == 25 * 3600


def test_a_wall_clock_time_inside_the_spring_forward_gap_fires_once_that_day():
    schedule = TimerSchedule.from_configuration(
        {"every": "1d", "at": "02:30", "timezone": "America/Los_Angeles"}
    )
    previous_slot = epoch_in_los_angeles(2026, 3, 7, 2, 30)
    gap_day_slot = schedule.following_slot(previous_slot, previous_slot)
    assert datetime.datetime.fromtimestamp(gap_day_slot, LOS_ANGELES).date() == datetime.date(
        2026, 3, 8
    )
    assert schedule.following_slot(gap_day_slot, gap_day_slot) == epoch_in_los_angeles(
        2026, 3, 9, 2, 30
    )


def test_a_two_day_anchored_timer_steps_two_local_days():
    schedule = TimerSchedule.from_configuration({"every": "2d", "at": "08:00", "timezone": "UTC"})
    slot = datetime.datetime(2026, 5, 4, 8, 0, tzinfo=datetime.timezone.utc).timestamp()
    assert schedule.following_slot(slot, slot) - slot == 2 * 86400


def test_at_without_every_defaults_to_daily():
    assert TimerSchedule.from_configuration({"at": "06:30"}).interval_seconds == 86400.0


@pytest.mark.parametrize(
    "configuration, expected_fragment",
    [
        ({}, "requires every"),
        ({"every": "soon"}, "invalid every"),
        ({"every": "0s"}, "longer than zero"),
        ({"every": "1d", "at": "8am"}, "invalid at"),
        ({"every": "1d", "at": "25:00"}, "invalid at"),
        ({"every": "1h", "at": "08:00"}, "whole number of days"),
        ({"every": "1d", "at": "08:00", "timezone": "Mars/Olympus"}, "Unknown time zone"),
        ({"every": "1h", "timezone": "UTC"}, "only applies together with at"),
        ({"every": "1h", "evry": "1h"}, "unknown field 'evry'"),
    ],
)
def test_bad_timer_configurations_are_described(configuration, expected_fragment):
    problems = describe_timer_configuration_problems(configuration)
    assert any(expected_fragment in problem for problem in problems), problems


def test_a_good_timer_configuration_has_no_problems():
    assert (
        describe_timer_configuration_problems(
            {"every": "1d", "at": "08:00", "timezone": "America/Los_Angeles"}
        )
        == []
    )


@pytest.mark.parametrize(
    "configuration, expected_fragment",
    [
        ({"after": "15m"}, "requires a string source"),
        ({"source": "heartbeat"}, "requires after"),
        ({"source": "heartbeat", "after": "a while"}, "invalid after"),
        ({"source": "heartbeat", "after": "0m"}, "longer than zero"),
        ({"source": "heartbeat", "after": "1m", "since": "x"}, "unknown field 'since'"),
    ],
)
def test_bad_silence_configurations_are_described(configuration, expected_fragment):
    problems = describe_silence_configuration_problems(configuration)
    assert any(expected_fragment in problem for problem in problems), problems


def test_time_of_day_parsing():
    assert parse_time_of_day("08:05") == datetime.time(8, 5)
    with pytest.raises(ValueError):
        parse_time_of_day("8:05")
