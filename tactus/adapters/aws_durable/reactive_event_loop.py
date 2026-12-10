"""The durable variant of the reactive event loop.

The local loop blocks on an inbox, runs handlers in one long-lived process and clears its
checkpoint log between events. None of that fits a durable function, which is replayed from the
top after every suspension and may not hold state in memory between invocations. This loop
keeps the same rule matching, timer scheduling, policy gate and outbox, but changes how the
loop itself runs:

- Every reading of real time or of the external store happens inside a saved step, so a
  replay takes the same branch the first run took.
- Each handler is one child context of the durable execution. A handler may pause for a person
  (a durable callback) and is replayed to the same point. When it has returned, replay uses its
  saved summary and does not walk its operations again.
- When no event is waiting, the loop registers a fresh callback, publishes its id through the
  store, looks at the store once more to close the race with a concurrent arrival, and
  suspends on the callback. The callback timeout is the time to the next timer, silence or
  outbox deadline, so an idle function costs nothing.
"""

import logging
import math
from typing import Any, Callable, Optional

from aws_durable_execution_sdk_python.config import CallbackConfig, Duration
from aws_durable_execution_sdk_python.exceptions import CallbackError, SuspendExecution

from tactus.adapters.aws_durable.reactive_session import (
    REACTIVE_HANDLER_CHECKPOINT_TYPE,
    REACTIVE_OBSERVE_CHECKPOINT_TYPE,
    REACTIVE_OUTBOX_DRAIN_CHECKPOINT_TYPE,
    REACTIVE_SESSION_START_CHECKPOINT_TYPE,
    REACTIVE_WAKE_REGISTER_CHECKPOINT_TYPE,
    ReactiveDurableSession,
)
from tactus.adapters.aws_durable.reactive_store import WakeCallbackRecord
from tactus.reactive.event_loop import PAUSE_EXCEPTIONS, ReactiveEventLoop
from tactus.reactive.reactive_scheduler import TIMER_KIND, ScheduledFiring
from tactus.reactive.timer_fire_hook import TimerFireAuthorization

logger = logging.getLogger(__name__)

MINIMUM_CALLBACK_TIMEOUT_SECONDS = 1


class DurableReactiveEventLoop(ReactiveEventLoop):
    """Runs a reactive procedure's rules inside a durable execution until a stop is requested."""

    def __init__(
        self, *loop_arguments: Any, durable_session: ReactiveDurableSession, **loop_options
    ):
        super().__init__(*loop_arguments, **loop_options)
        self.durable_session = durable_session

    def run_until_stopped(self) -> None:
        session_state = self.session_state
        session_state.loop_started.set()
        self._start_session_from_saved_step()
        while True:
            observation = self._observe_store_and_clock()
            observed_now = observation["now"]
            self.durable_session.decision_clock.set(observed_now)
            if observation["stop_requested"]:
                self.durable_session.stop_observed = True
                return
            firing = self._due_firing(observed_now)
            if firing is not None:
                self._run_firing_durably(firing)
            elif observation["claimed"] is not None:
                self._handle_event_durably(observation["claimed"], observed_now)
            elif self._outbox_is_due(observed_now):
                self._drain_outbox_durably()
            else:
                self._wait_for_wake(observed_now)

    def _checkpoint(self, function_to_run: Callable[[], Any], checkpoint_type: str) -> Any:
        return self.durable_session.execution_context.checkpoint(function_to_run, checkpoint_type)

    def _start_session_from_saved_step(self) -> None:
        durable_session = self.durable_session

        def read_session_start() -> dict[str, Any]:
            timer_names = [rule.name for rule in self._timer_rules()]
            return {
                "started_at": durable_session.read_real_time(),
                "timer_cursors": {
                    name: durable_session.store.load_timer_cursor(name) for name in timer_names
                },
                "outbound_queued": durable_session.dispatcher.queued_message_count() > 0,
            }

        saved_start = self._checkpoint(read_session_start, REACTIVE_SESSION_START_CHECKPOINT_TYPE)
        durable_session.decision_clock.set(saved_start["started_at"])
        if self.scheduler is not None:
            for timer_name, saved_cursor in saved_start["timer_cursors"].items():
                if saved_cursor is not None:
                    self.scheduler.cursor_store.save(timer_name, saved_cursor)
            self.scheduler.start()
        if saved_start["outbound_queued"]:
            durable_session.next_outbox_due_epoch_seconds = saved_start["started_at"]

    def _timer_rules(self) -> list[Any]:
        return list(self.scheduler.timer_rules) if self.scheduler is not None else []

    def _observe_store_and_clock(self) -> dict[str, Any]:
        durable_session = self.durable_session

        def read_store_and_clock() -> dict[str, Any]:
            previous_callback_id = durable_session.last_registered_callback_id
            if previous_callback_id is not None:
                durable_session.store.clear_wake_callback(previous_callback_id)
            stop_requested = durable_session.store.is_stop_requested()
            claimed_event = None if stop_requested else durable_session.inbox.claim_next()
            return {
                "now": durable_session.read_real_time(),
                "stop_requested": stop_requested,
                "claimed": (
                    None
                    if claimed_event is None
                    else {"sequence": claimed_event.sequence, "event": claimed_event.event}
                ),
            }

        return self._checkpoint(read_store_and_clock, REACTIVE_OBSERVE_CHECKPOINT_TYPE)

    def _due_firing(self, observed_now: float) -> Optional[ScheduledFiring]:
        if self.scheduler is None:
            return None
        return self.scheduler.next_due_firing(observed_now)

    def _outbox_is_due(self, observed_now: float) -> bool:
        due_epoch_seconds = self.durable_session.next_outbox_due_epoch_seconds
        return due_epoch_seconds is not None and due_epoch_seconds <= observed_now

    def _handle_event_durably(self, claimed: dict[str, Any], observed_now: float) -> None:
        session_state = self.session_state
        durable_session = self.durable_session
        event = claimed["event"]
        sequence = claimed["sequence"]
        session_state.in_flight_event = event
        self._note_arrival_for_silence_rules(event, observed_now)

        def run_handlers_and_finish_event() -> dict[str, Any]:
            session_state.policy_gate.record_event_receipt(event)
            try:
                matched_rule_count = self._run_matching_rules(event)
            except PAUSE_EXCEPTIONS:
                raise
            except Exception as handler_error:
                logger.error("Reactive handler failed for event: %s", handler_error, exc_info=True)
                durable_session.inbox.done(sequence)
                return self._handler_summary(failure_text=repr(handler_error))
            if matched_rule_count == 0 and self.when_nothing_matches == "archive":
                durable_session.inbox.archive(event)
            durable_session.inbox.done(sequence)
            return self._handler_summary(matched_rule_count=matched_rule_count)

        summary = self._checkpoint(run_handlers_and_finish_event, REACTIVE_HANDLER_CHECKPOINT_TYPE)
        self._restore_state_from(summary)
        if summary["failure"] is not None:
            session_state.failed_handler_count += 1
            session_state.recent_handler_failures.append(summary["failure"])
        else:
            if summary["matched_rule_count"] == 0:
                session_state.unmatched_event_count += 1
            session_state.handled_event_count += 1
        session_state.in_flight_event = None
        self.clear_accumulators_after_handler()
        self._drain_outbox_after_handler(summary)

    def _handler_summary(
        self, matched_rule_count: int = 0, failure_text: Optional[str] = None
    ) -> dict[str, Any]:
        summary = {
            "matched_rule_count": matched_rule_count,
            "failure": failure_text,
            "outbound_queued": self.durable_session.dispatcher.queued_message_count() > 0,
        }
        read_state_snapshot = self.session_state.read_state_snapshot
        if read_state_snapshot is not None:
            summary["state"] = read_state_snapshot()
        return summary

    def _restore_state_from(self, handler_summary: dict[str, Any]) -> None:
        # On the first run this puts back what the handler left; on a replay, where the
        # handler did not run, it is the only way the State it set comes back.
        restore_state_snapshot = self.session_state.restore_state_snapshot
        if restore_state_snapshot is not None and "state" in handler_summary:
            restore_state_snapshot(handler_summary["state"])

    def _run_firing_durably(self, firing: ScheduledFiring) -> None:
        session_state = self.session_state
        durable_session = self.durable_session
        session_state.in_flight_firing = firing

        def run_authorized_handler() -> dict[str, Any]:
            authorization = session_state.authorize_timer_fire(
                {"kind": firing.kind, "rule_name": firing.rule_name, **firing.payload}
            )
            failure_text = None
            try:
                if authorization.allowed:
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
                failure_text = repr(handler_error)
            if firing.kind == TIMER_KIND:
                durable_session.store.save_timer_cursor(
                    firing.rule_name,
                    {
                        "last_fired": firing.fired_at_epoch_seconds,
                        "last_scheduled_for": firing.scheduled_for_epoch_seconds,
                    },
                )
            summary = self._handler_summary(failure_text=failure_text)
            summary["allowed"] = bool(authorization.allowed)
            return summary

        summary = self._checkpoint(run_authorized_handler, REACTIVE_HANDLER_CHECKPOINT_TYPE)
        self._restore_state_from(summary)
        firing.authorization = TimerFireAuthorization(allowed=summary["allowed"])
        if summary["failure"] is not None:
            session_state.failed_handler_count += 1
            session_state.recent_handler_failures.append(summary["failure"])
        else:
            self._count_firing(firing)
        session_state.in_flight_firing = None
        self.scheduler.record_firing_complete(firing)
        self.clear_accumulators_after_handler()
        self._drain_outbox_after_handler(summary)

    def _drain_outbox_after_handler(self, handler_summary: dict[str, Any]) -> None:
        if handler_summary["outbound_queued"]:
            self._drain_outbox_durably()

    def _drain_outbox_durably(self) -> None:
        drain_summary = self._checkpoint(
            self.durable_session.dispatcher.drain_due_messages,
            REACTIVE_OUTBOX_DRAIN_CHECKPOINT_TYPE,
        )
        self.durable_session.next_outbox_due_epoch_seconds = drain_summary["next_due_epoch_seconds"]

    def _wake_deadline_epoch_seconds(self, observed_now: float) -> Optional[float]:
        candidate_deadlines = []
        if self.scheduler is not None:
            seconds_until_rule_deadline = self.scheduler.seconds_until_next_deadline(observed_now)
            if seconds_until_rule_deadline is not None:
                candidate_deadlines.append(observed_now + seconds_until_rule_deadline)
        outbox_due = self.durable_session.next_outbox_due_epoch_seconds
        if outbox_due is not None:
            candidate_deadlines.append(outbox_due)
        return min(candidate_deadlines) if candidate_deadlines else None

    def _wait_for_wake(self, observed_now: float) -> None:
        """Suspend on a fresh callback until an event arrives or the next deadline passes."""
        durable_session = self.durable_session
        wake_deadline = self._wake_deadline_epoch_seconds(observed_now)
        timeout_seconds = (
            0
            if wake_deadline is None
            else max(MINIMUM_CALLBACK_TIMEOUT_SECONDS, math.ceil(wake_deadline - observed_now))
        )
        callback_name = (
            f"{durable_session.wake_callback_name_prefix}_{durable_session.idle_cycle_count:05d}"
        )
        durable_session.idle_cycle_count += 1
        wake_callback = durable_session.execution_context.durable_context.create_callback(
            name=callback_name,
            config=CallbackConfig(timeout=Duration.from_seconds(timeout_seconds)),
        )

        def register_callback_and_look_again() -> dict[str, Any]:
            durable_session.store.register_wake_callback(
                WakeCallbackRecord(
                    callback_id=wake_callback.callback_id,
                    registered_at_epoch_seconds=observed_now,
                    wake_deadline_epoch_seconds=wake_deadline,
                )
            )
            durable_session.last_registered_callback_id = wake_callback.callback_id
            return {
                "arrived_during_registration": (
                    durable_session.store.is_stop_requested()
                    or durable_session.inbox.claim_next() is not None
                )
            }

        registration = self._checkpoint(
            register_callback_and_look_again, REACTIVE_WAKE_REGISTER_CHECKPOINT_TYPE
        )
        durable_session.last_registered_callback_id = wake_callback.callback_id
        if registration["arrived_during_registration"]:
            return
        try:
            wake_callback.result()
        except SuspendExecution as suspension:
            durable_session.scope.record_suspension(suspension)
            raise
        except CallbackError:
            logger.info("Wake callback %s ended without a payload", callback_name)
