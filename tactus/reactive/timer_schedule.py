"""When a timer rule is due: fixed intervals and anchored wall-clock times of day."""

import datetime
import re
from dataclasses import dataclass
from typing import Any, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from tactus.reactive.duration_text import SECONDS_PER_DURATION_UNIT, parse_duration_seconds

SECONDS_PER_DAY = SECONDS_PER_DURATION_UNIT["d"]
TIME_OF_DAY_PATTERN = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
ALLOWED_TIMER_FIELD_NAMES = frozenset({"every", "at", "timezone", "handle"})
ALLOWED_SILENCE_FIELD_NAMES = frozenset({"source", "after", "when", "handle"})
DEFAULT_TIMER_TIMEZONE_NAME = "UTC"


def parse_time_of_day(time_of_day_text: Any) -> datetime.time:
    if not isinstance(time_of_day_text, str) or not TIME_OF_DAY_PATTERN.match(time_of_day_text):
        raise ValueError(
            f"Not a time of day: {time_of_day_text!r}. Use 24-hour HH:MM, as in 08:00."
        )
    hour_text, minute_text = time_of_day_text.split(":")
    return datetime.time(int(hour_text), int(minute_text))


def load_time_zone(time_zone_name: Any) -> ZoneInfo:
    if not isinstance(time_zone_name, str) or not time_zone_name:
        raise ValueError(f"Not an IANA time zone name: {time_zone_name!r}")
    try:
        return ZoneInfo(time_zone_name)
    except (ZoneInfoNotFoundError, ValueError, OSError) as lookup_error:
        raise ValueError(
            f"Unknown time zone {time_zone_name!r}. Use an IANA name such as America/Los_Angeles."
        ) from lookup_error


def describe_timer_configuration_problems(timer_configuration: dict[str, Any]) -> list[str]:
    """Every reason an On.timer table is wrong, empty when it is acceptable."""
    problems: list[str] = []
    for field_name in timer_configuration:
        if field_name not in ALLOWED_TIMER_FIELD_NAMES:
            problems.append(
                f"unknown field '{field_name}'. Timers accept every, at, timezone and handle."
            )
    every_value = timer_configuration.get("every")
    at_value = timer_configuration.get("at")
    timezone_value = timer_configuration.get("timezone")
    interval_seconds: Optional[float] = None
    if every_value is None and at_value is None:
        problems.append('requires every = "..." or at = "HH:MM".')
    if every_value is not None:
        try:
            interval_seconds = parse_duration_seconds(every_value)
            if interval_seconds <= 0:
                problems.append("every must be longer than zero.")
        except ValueError as duration_error:
            problems.append(f"invalid every: {duration_error}")
    if at_value is not None:
        try:
            parse_time_of_day(at_value)
        except ValueError as time_error:
            problems.append(f"invalid at: {time_error}")
        if interval_seconds is not None and (
            interval_seconds < SECONDS_PER_DAY or interval_seconds % SECONDS_PER_DAY != 0
        ):
            problems.append('at needs every to be a whole number of days, such as every = "1d".')
    if timezone_value is not None:
        if at_value is None:
            problems.append("timezone only applies together with at.")
        try:
            load_time_zone(timezone_value)
        except ValueError as zone_error:
            problems.append(f"invalid timezone: {zone_error}")
    return problems


def describe_silence_configuration_problems(silence_configuration: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    for field_name in silence_configuration:
        if field_name not in ALLOWED_SILENCE_FIELD_NAMES:
            problems.append(
                f"unknown field '{field_name}'. Silence rules accept source, after, when and handle."
            )
    if not isinstance(silence_configuration.get("source"), str):
        problems.append("requires a string source.")
    after_value = silence_configuration.get("after")
    if after_value is None:
        problems.append('requires after = "...", such as after = "15m".')
    else:
        try:
            if parse_duration_seconds(after_value) <= 0:
                problems.append("after must be longer than zero.")
        except ValueError as duration_error:
            problems.append(f"invalid after: {duration_error}")
    return problems


@dataclass(frozen=True)
class TimerSchedule:
    """Computes due moments, in epoch seconds, for one timer rule."""

    interval_seconds: float
    time_of_day: Optional[datetime.time]
    time_zone: ZoneInfo

    @classmethod
    def from_configuration(cls, timer_configuration: dict[str, Any]) -> "TimerSchedule":
        problems = describe_timer_configuration_problems(timer_configuration)
        if problems:
            raise ValueError("; ".join(problems))
        every_value = timer_configuration.get("every")
        at_value = timer_configuration.get("at")
        interval_seconds = (
            parse_duration_seconds(every_value) if every_value is not None else SECONDS_PER_DAY
        )
        return cls(
            interval_seconds=interval_seconds,
            time_of_day=parse_time_of_day(at_value) if at_value is not None else None,
            time_zone=load_time_zone(
                timer_configuration.get("timezone") or DEFAULT_TIMER_TIMEZONE_NAME
            ),
        )

    @property
    def is_anchored_to_wall_clock(self) -> bool:
        return self.time_of_day is not None

    def first_slot_after(self, moment_epoch_seconds: float) -> float:
        if self.time_of_day is None:
            return moment_epoch_seconds + self.interval_seconds
        local_date = self._local_date_of(moment_epoch_seconds)
        todays_slot = self._slot_on(local_date)
        if todays_slot > moment_epoch_seconds:
            return todays_slot
        return self._slot_on(local_date + datetime.timedelta(days=1))

    def following_slot(
        self, previous_slot_epoch_seconds: float, fired_at_epoch_seconds: float
    ) -> float:
        """The first slot after the previous one that is also after the moment of firing."""
        if self.time_of_day is None:
            skipped_intervals = int(
                (fired_at_epoch_seconds - previous_slot_epoch_seconds) // self.interval_seconds
            )
            return previous_slot_epoch_seconds + self.interval_seconds * max(
                1, skipped_intervals + 1
            )
        day_step = datetime.timedelta(days=int(self.interval_seconds // SECONDS_PER_DAY))
        candidate_date = self._local_date_of(previous_slot_epoch_seconds) + day_step
        candidate_slot = self._slot_on(candidate_date)
        while candidate_slot <= fired_at_epoch_seconds:
            candidate_date += day_step
            candidate_slot = self._slot_on(candidate_date)
        return candidate_slot

    def _local_date_of(self, epoch_seconds: float) -> datetime.date:
        return datetime.datetime.fromtimestamp(epoch_seconds, self.time_zone).date()

    def _slot_on(self, local_date: datetime.date) -> float:
        local_moment = datetime.datetime.combine(
            local_date, self.time_of_day, tzinfo=self.time_zone
        )
        return local_moment.timestamp()
