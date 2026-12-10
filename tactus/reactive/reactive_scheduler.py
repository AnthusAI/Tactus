"""Deadlines for On.timer and On.silence rules, kept on the procedure's own clock."""

import datetime
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from tactus.reactive.duration_text import parse_duration_seconds
from tactus.reactive.timer_cursor_store import MemoryTimerCursorStore, TimerCursorStore
from tactus.reactive.timer_schedule import TimerSchedule

TIMER_KIND = "timer"
SILENCE_KIND = "silence"


@dataclass
class ReactiveTimerRule:
    name: str
    schedule: TimerSchedule
    handle: Callable[[Any], Any]


@dataclass
class ReactiveSilenceRule:
    name: str
    source: str
    after_seconds: float
    handle: Callable[[Any], Any]
    when: Optional[Callable[[Any], Any]] = None


@dataclass
class ScheduledFiring:
    """One due firing, frozen at the moment it was first attempted so a resume repeats it."""

    kind: str
    rule_name: str
    handle: Callable[[Any], Any]
    scheduled_for_epoch_seconds: float
    fired_at_epoch_seconds: float
    payload: dict[str, Any]
    authorization: Any = None


@dataclass
class _TimerState:
    rule: ReactiveTimerRule
    next_slot_epoch_seconds: float
    last_fired_epoch_seconds: float


@dataclass
class _SilenceState:
    rule: ReactiveSilenceRule
    last_seen_epoch_seconds: Optional[float]
    deadline_epoch_seconds: Optional[float]


def iso_text_in_utc(epoch_seconds: float) -> str:
    return datetime.datetime.fromtimestamp(epoch_seconds, datetime.timezone.utc).isoformat()


def iso_text_in_zone(epoch_seconds: float, time_zone: Any) -> str:
    return datetime.datetime.fromtimestamp(epoch_seconds, time_zone).isoformat()


def duration_text_for_seconds(total_seconds: float) -> str:
    """Compact text such as 15m or 1h30m, used as silence.quiet_for."""
    remaining_seconds = int(round(total_seconds))
    if remaining_seconds <= 0:
        return "0s"
    pieces = []
    for unit_name, unit_seconds in (("d", 86400), ("h", 3600), ("m", 60), ("s", 1)):
        unit_count, remaining_seconds = divmod(remaining_seconds, unit_seconds)
        if unit_count:
            pieces.append(f"{unit_count}{unit_name}")
    return "".join(pieces)


@dataclass
class ReactiveScheduler:
    """Decides what is due and when the loop should next wake up; it never sleeps itself."""

    timer_rules: list[ReactiveTimerRule] = field(default_factory=list)
    silence_rules: list[ReactiveSilenceRule] = field(default_factory=list)
    clock: Callable[[], float] = None
    cursor_store: TimerCursorStore = field(default_factory=MemoryTimerCursorStore)

    def __post_init__(self) -> None:
        self._timer_states: list[_TimerState] = []
        self._silence_states: list[_SilenceState] = []
        self._started = False

    @property
    def has_rules(self) -> bool:
        return bool(self.timer_rules or self.silence_rules)

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        started_at = self.clock()
        for timer_rule in self.timer_rules:
            self._timer_states.append(self._restore_timer_state(timer_rule, started_at))
        for silence_rule in self.silence_rules:
            self._silence_states.append(
                _SilenceState(
                    rule=silence_rule,
                    last_seen_epoch_seconds=None,
                    deadline_epoch_seconds=started_at + silence_rule.after_seconds,
                )
            )

    def seconds_until_next_deadline(self, now_epoch_seconds: float) -> Optional[float]:
        deadlines = self._pending_deadlines()
        if not deadlines:
            return None
        return max(0.0, min(deadlines) - now_epoch_seconds)

    def next_due_firing(self, now_epoch_seconds: float) -> Optional[ScheduledFiring]:
        """The earliest firing whose deadline has passed; ties keep declaration order."""
        earliest: Optional[tuple[float, int, str, Any]] = None
        order_index = 0
        for timer_state in self._timer_states:
            if timer_state.next_slot_epoch_seconds <= now_epoch_seconds:
                candidate = (
                    timer_state.next_slot_epoch_seconds,
                    order_index,
                    TIMER_KIND,
                    timer_state,
                )
                earliest = (
                    candidate if earliest is None or candidate[:2] < earliest[:2] else earliest
                )
            order_index += 1
        for silence_state in self._silence_states:
            deadline = silence_state.deadline_epoch_seconds
            if deadline is not None and deadline <= now_epoch_seconds:
                candidate = (deadline, order_index, SILENCE_KIND, silence_state)
                earliest = (
                    candidate if earliest is None or candidate[:2] < earliest[:2] else earliest
                )
            order_index += 1
        if earliest is None:
            return None
        _, _, kind, state = earliest
        if kind == TIMER_KIND:
            return self._build_timer_firing(state, now_epoch_seconds)
        return self._build_silence_firing(state, now_epoch_seconds)

    def observe_event(
        self, event: dict[str, Any], lua_event: Any, arrived_at_epoch_seconds: float
    ) -> None:
        """A matching event restarts the countdown of every silence rule watching its source."""
        for silence_state in self._silence_states:
            rule = silence_state.rule
            if rule.source != event.get("source"):
                continue
            if rule.when is not None and not self._condition_holds(rule, lua_event):
                continue
            silence_state.last_seen_epoch_seconds = arrived_at_epoch_seconds
            silence_state.deadline_epoch_seconds = arrived_at_epoch_seconds + rule.after_seconds

    def record_firing_complete(self, firing: ScheduledFiring) -> None:
        if firing.kind == TIMER_KIND:
            timer_state = next(s for s in self._timer_states if s.rule.name == firing.rule_name)
            timer_state.last_fired_epoch_seconds = firing.fired_at_epoch_seconds
            timer_state.next_slot_epoch_seconds = timer_state.rule.schedule.following_slot(
                firing.scheduled_for_epoch_seconds, firing.fired_at_epoch_seconds
            )
            self.cursor_store.save(
                firing.rule_name,
                {
                    "last_fired": firing.fired_at_epoch_seconds,
                    "last_scheduled_for": firing.scheduled_for_epoch_seconds,
                },
            )
            return
        silence_state = next(s for s in self._silence_states if s.rule.name == firing.rule_name)
        silence_state.deadline_epoch_seconds = None

    def _restore_timer_state(self, timer_rule: ReactiveTimerRule, started_at: float) -> _TimerState:
        saved_cursor = self.cursor_store.load(timer_rule.name)
        if saved_cursor is None:
            return _TimerState(
                rule=timer_rule,
                next_slot_epoch_seconds=timer_rule.schedule.first_slot_after(started_at),
                last_fired_epoch_seconds=started_at,
            )
        return _TimerState(
            rule=timer_rule,
            next_slot_epoch_seconds=timer_rule.schedule.following_slot(
                saved_cursor["last_scheduled_for"], saved_cursor["last_fired"]
            ),
            last_fired_epoch_seconds=saved_cursor["last_fired"],
        )

    def _pending_deadlines(self) -> list[float]:
        deadlines = [state.next_slot_epoch_seconds for state in self._timer_states]
        deadlines.extend(
            state.deadline_epoch_seconds
            for state in self._silence_states
            if state.deadline_epoch_seconds is not None
        )
        return deadlines

    def _build_timer_firing(self, timer_state: _TimerState, now: float) -> ScheduledFiring:
        rule = timer_state.rule
        zone = rule.schedule.time_zone
        slot = timer_state.next_slot_epoch_seconds
        return ScheduledFiring(
            kind=TIMER_KIND,
            rule_name=rule.name,
            handle=rule.handle,
            scheduled_for_epoch_seconds=slot,
            fired_at_epoch_seconds=now,
            payload={
                "name": rule.name,
                "fired_at": iso_text_in_utc(now),
                "last_fired": iso_text_in_utc(timer_state.last_fired_epoch_seconds),
                "scheduled_for": iso_text_in_zone(slot, zone),
            },
        )

    def _build_silence_firing(self, silence_state: _SilenceState, now: float) -> ScheduledFiring:
        rule = silence_state.rule
        deadline = silence_state.deadline_epoch_seconds
        quiet_since = deadline - rule.after_seconds
        payload = {
            "name": rule.name,
            "source": rule.source,
            "fired_at": iso_text_in_utc(now),
            "scheduled_for": iso_text_in_utc(deadline),
            "quiet_for": duration_text_for_seconds(now - quiet_since),
            "quiet_for_seconds": now - quiet_since,
        }
        if silence_state.last_seen_epoch_seconds is not None:
            payload["last_seen"] = iso_text_in_utc(silence_state.last_seen_epoch_seconds)
        return ScheduledFiring(
            kind=SILENCE_KIND,
            rule_name=rule.name,
            handle=rule.handle,
            scheduled_for_epoch_seconds=deadline,
            fired_at_epoch_seconds=now,
            payload=payload,
        )

    def _condition_holds(self, rule: ReactiveSilenceRule, lua_event: Any) -> bool:
        try:
            return bool(rule.when(lua_event))
        except Exception:
            return False


def silence_rule_from_registered(rule: dict[str, Any]) -> ReactiveSilenceRule:
    return ReactiveSilenceRule(
        name=rule["name"],
        source=rule["source"],
        after_seconds=parse_duration_seconds(rule["after"]),
        handle=rule["handle"],
        when=rule.get("when"),
    )


def timer_rule_from_registered(rule: dict[str, Any]) -> ReactiveTimerRule:
    return ReactiveTimerRule(
        name=rule["name"],
        schedule=TimerSchedule.from_configuration(rule["configuration"]),
        handle=rule["handle"],
    )
