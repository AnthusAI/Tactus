"""Serial, first-in-first-out handling of events by reactive rules."""

import collections
import logging
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from tactus.core.exceptions import (
    ProcedureWaitingForChildren,
    ProcedureWaitingForHuman,
    ProcedureWaitingForTime,
)
from tactus.reactive.event_inbox import EventInbox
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
    handled_event_count: int = 0
    unmatched_event_count: int = 0
    failed_handler_count: int = 0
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
    ):
        self.rules = rules
        self.session_state = session_state
        self.convert_event_for_lua = convert_event_for_lua
        self.is_stop_signal = is_stop_signal
        self.clear_checkpoints_after_handler = clear_checkpoints_after_handler
        self.clear_accumulators_after_handler = clear_accumulators_after_handler
        self.when_nothing_matches = when_nothing_matches
        self.run_conflict = run_conflict

    def run_until_stopped(self) -> None:
        session_state = self.session_state
        session_state.loop_started.set()
        while not session_state.stop_requested.is_set():
            event = session_state.in_flight_event
            if event is None:
                event = session_state.inbox.next(timeout_seconds=None)
                if event is None:
                    if session_state.inbox.is_closed():
                        return
                    continue
                session_state.in_flight_event = event
                session_state.policy_gate.record_event_receipt(event)
            self._handle_event_to_completion(event)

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
