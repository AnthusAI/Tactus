"""Serial, first-in-first-out handling of events by reactive rules."""

import collections
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from tactus.core.exceptions import (
    ProcedureWaitingForChildren,
    ProcedureWaitingForHuman,
    ProcedureWaitingForTime,
)
from tactus.reactive.event_inbox import EventInbox
from tactus.reactive.reactive_scheduler import ReactiveScheduler, ScheduledFiring
from tactus.reactive.timer_fire_hook import TimerFireAuthorizer, allow_every_timer_fire
from tactus.reactive.policy_gate import ReactivePolicyGate

logger = logging.getLogger(__name__)

RECENT_HANDLER_FAILURE_CAPACITY = 100

PAUSE_EXCEPTIONS = (
    ProcedureWaitingForHuman,
    ProcedureWaitingForChildren,
    ProcedureWaitingForTime,
)


@dataclass
class ReactiveEventRule:
    """One On.event rule: a source filter, an optional condition and a handler."""

    name: str
    source: str
    handle: Callable[[Any], Any]
    when: Optional[Callable[[Any], Any]] = None
    condition_kind: str = "always"
    matcher: Optional[Any] = None


@dataclass
class ReactiveSessionState:
    """State that outlives a single execution, so a paused handler can resume."""

    inbox: EventInbox
    outbox_dispatcher: Optional[Any] = None
    policy_gate: ReactivePolicyGate = field(default_factory=ReactivePolicyGate)
    accepted_sources: Optional[frozenset[str]] = None
    stop_requested: threading.Event = field(default_factory=threading.Event)
    loop_started: threading.Event = field(default_factory=threading.Event)
    in_flight_event: Optional[dict[str, Any]] = None
    procedure_clock: Callable[[], float] = time.time
    authorize_timer_fire: TimerFireAuthorizer = allow_every_timer_fire
    timer_cursor_store: Optional[Any] = None
    in_flight_firing: Optional[ScheduledFiring] = None
    fired_timer_count: int = 0
    fired_silence_count: int = 0
    denied_timer_fire_count: int = 0
    handled_event_count: int = 0
    unmatched_event_count: int = 0
    failed_handler_count: int = 0
    event_rules: list = field(default_factory=list)
    convert_event_for_lua: Optional[Callable[[dict[str, Any]], Any]] = None
    event_loop_factory: Optional[Callable[..., Any]] = None
    # Read and replace the procedure's State as plain data. A durable host saves the State
    # with each handler's result, so a replayed handler leaves the State it left the first time.
    read_state_snapshot: Optional[Callable[[], dict[str, Any]]] = None
    restore_state_snapshot: Optional[Callable[[dict[str, Any]], None]] = None
    recent_handler_failures: collections.deque = field(
        default_factory=lambda: collections.deque(maxlen=RECENT_HANDLER_FAILURE_CAPACITY)
    )

    def request_stop(self) -> None:
        self.stop_requested.set()
        self.inbox.close()


class ReactiveEventLoop:
    """Hands each inbox event to matching rules, one event at a time, in arrival order."""

    def __init__(
        self,
        rules: list[ReactiveEventRule],
        session_state: ReactiveSessionState,
        convert_event_for_lua: Callable[[dict[str, Any]], Any],
        is_stop_signal: Callable[[Any], bool],
        clear_checkpoints_after_handler: Callable[[], None],
        clear_accumulators_after_handler: Callable[[], None],
        when_nothing_matches: str = "archive",
        run_conflict: str = "all",
        scheduler: Optional[ReactiveScheduler] = None,
    ):
        self.rules = rules
        self.session_state = session_state
        self.convert_event_for_lua = convert_event_for_lua
        self.is_stop_signal = is_stop_signal
        self.clear_checkpoints_after_handler = clear_checkpoints_after_handler
        self.clear_accumulators_after_handler = clear_accumulators_after_handler
        self.when_nothing_matches = when_nothing_matches
        self.run_conflict = run_conflict
        self.scheduler = scheduler

    def run_until_stopped(self) -> None:
        session_state = self.session_state
        if self.scheduler is not None:
            self.scheduler.start()
        session_state.loop_started.set()
        while not session_state.stop_requested.is_set():
            if session_state.in_flight_event is None and self._fire_due_rule_if_any():
                continue
            event = session_state.in_flight_event
            if event is None:
                event = session_state.inbox.next(
                    timeout_seconds=self._seconds_until_next_deadline()
                )
                if event is None:
                    if session_state.inbox.is_closed():
                        return
                    continue
                session_state.in_flight_event = event
                self._note_arrival_for_silence_rules(event, session_state.procedure_clock())
                session_state.policy_gate.record_event_receipt(event)
            self._handle_event_to_completion(event)

    def _seconds_until_next_deadline(self) -> Optional[float]:
        if self.scheduler is None:
            return None
        return self.scheduler.seconds_until_next_deadline(self.session_state.procedure_clock())

    def _note_arrival_for_silence_rules(self, event: dict[str, Any], arrived_at: float) -> None:
        if self.scheduler is not None:
            self.scheduler.observe_event(event, self.convert_event_for_lua(event), arrived_at)

    def _fire_due_rule_if_any(self) -> bool:
        session_state = self.session_state
        if self.scheduler is None:
            return False
        firing = session_state.in_flight_firing
        if firing is None:
            firing = self.scheduler.next_due_firing(session_state.procedure_clock())
            if firing is None:
                return False
            session_state.in_flight_firing = firing
        self._run_firing_to_completion(firing)
        return True

    def _run_firing_to_completion(self, firing: ScheduledFiring) -> None:
        session_state = self.session_state
        if firing.authorization is None:
            firing.authorization = session_state.authorize_timer_fire(
                {"kind": firing.kind, "rule_name": firing.rule_name, **firing.payload}
            )
        try:
            if firing.authorization.allowed:
                firing.handle(self.convert_event_for_lua(firing.payload))
        except PAUSE_EXCEPTIONS:
            raise
        except Exception as handler_error:
            logger.error(
                "Reactive %s '%s' handler failed: %s",
                firing.kind,
                firing.rule_name,
                handler_error,
                exc_info=True,
            )
            session_state.failed_handler_count += 1
            session_state.recent_handler_failures.append(repr(handler_error))
        else:
            self._count_firing(firing)
        session_state.in_flight_firing = None
        self.scheduler.record_firing_complete(firing)
        self.clear_checkpoints_after_handler()
        self.clear_accumulators_after_handler()

    def _count_firing(self, firing: ScheduledFiring) -> None:
        session_state = self.session_state
        if not firing.authorization.allowed:
            session_state.denied_timer_fire_count += 1
        elif firing.kind == "timer":
            session_state.fired_timer_count += 1
        else:
            session_state.fired_silence_count += 1

    def _handle_event_to_completion(self, event: dict[str, Any]) -> None:
        session_state = self.session_state
        try:
            matched_rule_count = self._run_matching_rules(event)
        except PAUSE_EXCEPTIONS:
            raise
        except Exception as handler_error:
            logger.error("Reactive handler failed for event: %s", handler_error, exc_info=True)
            session_state.failed_handler_count += 1
            session_state.recent_handler_failures.append(repr(handler_error))
            self._finish_event()
            return
        if matched_rule_count == 0:
            self._dispose_of_unmatched_event(event)
        session_state.handled_event_count += 1
        self._finish_event()

    def _finish_event(self) -> None:
        finished_event = self.session_state.in_flight_event
        self.session_state.in_flight_event = None
        if finished_event is not None:
            self.session_state.inbox.done(finished_event)
        self.clear_checkpoints_after_handler()
        self.clear_accumulators_after_handler()

    def _dispose_of_unmatched_event(self, event: dict[str, Any]) -> None:
        self.session_state.unmatched_event_count += 1
        if self.when_nothing_matches == "archive":
            self.session_state.inbox.archive(event)

    def _run_matching_rules(self, event: dict[str, Any]) -> int:
        lua_event = self.convert_event_for_lua(event)
        matched_rule_count = 0
        for rule in self.rules:
            if rule.source != event.get("source"):
                continue
            if not self._rule_condition_holds(rule, lua_event):
                continue
            matched_rule_count += 1
            handler_result = rule.handle(lua_event)
            if self.run_conflict == "first" or self.is_stop_signal(handler_result):
                break
        return matched_rule_count

    def _rule_condition_holds(self, rule: ReactiveEventRule, lua_event: Any) -> bool:
        if rule.when is None:
            return True
        try:
            return bool(rule.when(lua_event))
        except PAUSE_EXCEPTIONS:
            raise
        except Exception as condition_error:
            logger.warning(
                "Reactive rule '%s' condition failed and counts as not matching: %s",
                rule.name,
                condition_error,
            )
            return False
