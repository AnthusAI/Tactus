"""An in-process handle on a reactive procedure running in a background thread."""

import asyncio
import datetime
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from tactus.adapters.memory import MemoryStorage
from tactus.core.registry import OUTBOX_EVENT_SOURCE, SEND_DENIED_EVENT_KIND
from tactus.core.runtime import TactusRuntime
from tactus.reactive.adapter_selection import (
    reactive_adapters_for_storage,
    timer_cursor_store_for_storage,
)
from tactus.reactive.event_loop import ReactiveSessionState
from tactus.reactive.outbound_sinks import OutboundSink
from tactus.reactive.outbox_dispatcher import OutboxDispatcher, PreDispatchAuthorizer
from tactus.reactive.policy_gate import ReactivePolicyGate
from tactus.reactive.timer_fire_hook import TimerFireAuthorization, TimerFireAuthorizer

PAUSED_STATUSES = frozenset({"WAITING_FOR_HUMAN", "WAITING_FOR_CHILDREN", "WAITING_FOR_TIME"})


class RunningReactiveProcedure:
    """Delivers events to a reactive procedure and stops it."""

    def __init__(
        self,
        source: str,
        procedure_id: str,
        source_file_path: Optional[str] = None,
        retain_message_history_across_handlers: bool = False,
        run_name: Optional[str] = None,
        outbox_clock: Callable[[], float] = time.time,
        procedure_clock: Callable[[], float] = time.time,
        reactive_inbox: Optional[Any] = None,
        authorize_timer_fire: Optional[TimerFireAuthorizer] = None,
        authorize_before_dispatch: Optional[PreDispatchAuthorizer] = None,
        on_outbound: Optional[OutboundSink] = None,
        **runtime_options: Any,
    ):
        self._source = source
        self._procedure_id = procedure_id
        self._source_file_path = source_file_path
        self._retain_message_history = retain_message_history_across_handlers
        self._runtime_options = dict(runtime_options)
        self._runtime_options.setdefault("storage_backend", MemoryStorage())
        self._runtime_options.setdefault("run_id", f"{procedure_id}-reactive")
        self._run_name = run_name or procedure_id
        default_inbox, reactive_outbox = reactive_adapters_for_storage(
            self._runtime_options["storage_backend"], self._run_name
        )
        reactive_inbox = reactive_inbox if reactive_inbox is not None else default_inbox
        policy_gate = ReactivePolicyGate()
        self._outbox_dispatcher = OutboxDispatcher(
            outbox=reactive_outbox,
            clock=outbox_clock,
            authorize_before_dispatch=authorize_before_dispatch
            or policy_gate.authorize_outbox_dispatch,
            on_denied_send=self._raise_outbox_denial_event,
            on_dispatched_send=policy_gate.record_outbox_dispatched,
        )
        if on_outbound is not None:
            self._outbox_dispatcher.add_sink(on_outbound)
        self._session_state = ReactiveSessionState(
            inbox=reactive_inbox,
            outbox_dispatcher=self._outbox_dispatcher,
            policy_gate=policy_gate,
            procedure_clock=procedure_clock,
            authorize_timer_fire=authorize_timer_fire
            or _timer_fire_authorizer_backed_by(policy_gate),
            timer_cursor_store=timer_cursor_store_for_storage(
                self._runtime_options["storage_backend"], self._run_name
            ),
        )
        self._thread: Optional[threading.Thread] = None
        self._last_execution_result: Optional[dict[str, Any]] = None
        self._thread_failure: Optional[BaseException] = None
        self._accepted_event_count = 0

    @property
    def session_state(self) -> ReactiveSessionState:
        return self._session_state

    @property
    def last_execution_result(self) -> Optional[dict[str, Any]]:
        return self._last_execution_result

    @property
    def paused_status(self) -> Optional[str]:
        result = self._last_execution_result
        if result is not None and result.get("status") in PAUSED_STATUSES:
            return result["status"]
        return None

    @property
    def outbox_dispatcher(self) -> OutboxDispatcher:
        return self._outbox_dispatcher

    def on_outbound(self, callback: OutboundSink) -> None:
        self._outbox_dispatcher.add_sink(callback)

    def queued_outbound_count(self) -> int:
        return self._outbox_dispatcher.queued_message_count()

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, startup_timeout_seconds: float = 30.0) -> "RunningReactiveProcedure":
        self._accepted_event_count += self._session_state.inbox.pending_event_count()
        self._outbox_dispatcher.start()
        self._launch_execution_thread()
        self._await_event_loop_or_exit(startup_timeout_seconds)
        return self

    def resume(self, startup_timeout_seconds: float = 30.0) -> "RunningReactiveProcedure":
        if self.is_running():
            raise RuntimeError("The reactive procedure is already running")
        if self.paused_status is None:
            raise RuntimeError("The reactive procedure is not paused")
        self._session_state.loop_started.clear()
        self._launch_execution_thread()
        self._await_event_loop_or_exit(startup_timeout_seconds)
        return self

    def send(self, event: dict[str, Any]) -> bool:
        if not isinstance(event, dict):
            raise TypeError("A reactive event must be a dict")
        event_source = event.get("source")
        if not isinstance(event_source, str) or not event_source:
            raise ValueError("A reactive event requires a non-empty string 'source'")
        accepted_sources = self._session_state.accepted_sources
        if accepted_sources is not None and event_source not in accepted_sources:
            raise ValueError(f"Event source '{event_source}' is not declared in Inbox sources")
        stamped_event = dict(event)
        stamped_event["received_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        was_accepted = self._session_state.inbox.accept(stamped_event)
        if was_accepted:
            self._accepted_event_count += 1
        return was_accepted

    def archived_events(self) -> list[dict[str, Any]]:
        return self._session_state.inbox.archived()

    def wait_until_idle(self, timeout_seconds: float = 30.0) -> bool:
        deadline = datetime.datetime.now() + datetime.timedelta(seconds=timeout_seconds)
        while datetime.datetime.now() < deadline:
            if self.paused_status is not None or not self.is_running():
                return True
            session_state = self._session_state
            finished_event_count = (
                session_state.handled_event_count + session_state.failed_handler_count
            )
            if finished_event_count >= self._accepted_event_count:
                return True
            time.sleep(0.002)
        return False

    def stop(self, timeout_seconds: Optional[float] = 30.0) -> Optional[dict[str, Any]]:
        self._session_state.request_stop()
        if self._thread is not None:
            self._thread.join(timeout=timeout_seconds)
        self._outbox_dispatcher.stop(timeout_seconds=timeout_seconds)
        return self._last_execution_result

    def _raise_outbox_denial_event(
        self, denied_message: dict[str, Any], authorization: Any
    ) -> None:
        was_accepted = self._session_state.inbox.put(
            {
                "source": OUTBOX_EVENT_SOURCE,
                "kind": SEND_DENIED_EVENT_KIND,
                "id": f"outbox-denied-{denied_message['id']}",
                "channel": denied_message["channel"],
                "message_id": denied_message["id"],
                "to": denied_message.get("to"),
                "denying_rule_id": authorization.denying_rule_id,
                "reason": authorization.reason,
                "received_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            }
        )
        if was_accepted:
            self._accepted_event_count += 1

    def _launch_execution_thread(self) -> None:
        self._thread_failure = None
        self._last_execution_result = None
        self._thread = threading.Thread(
            target=self._execute_in_thread, name=f"reactive-{self._procedure_id}", daemon=True
        )
        self._thread.start()

    def _execute_in_thread(self) -> None:
        try:
            runtime = TactusRuntime(
                procedure_id=self._procedure_id,
                source_file_path=self._source_file_path,
                reactive_session_state=self._session_state,
                retain_message_history_across_handlers=self._retain_message_history,
                **self._runtime_options,
            )
            self._last_execution_result = asyncio.run(
                runtime.execute(self._source, context={}, format="lua")
            )
        except BaseException as thread_failure:
            self._thread_failure = thread_failure
        finally:
            self._session_state.loop_started.set()

    def _await_event_loop_or_exit(self, startup_timeout_seconds: float) -> None:
        if not self._session_state.loop_started.wait(timeout=startup_timeout_seconds):
            raise TimeoutError("The reactive procedure did not start in time")
        if self._thread_failure is not None:
            raise RuntimeError(
                f"The reactive procedure failed to start: {self._thread_failure}"
            ) from self._thread_failure
        result = self._last_execution_result
        if result is not None and not result.get("success") and not self.paused_status:
            raise RuntimeError(
                f"The reactive procedure failed to start: {result.get('error') or result}"
            )


def start(path_or_source: str, **options: Any) -> RunningReactiveProcedure:
    """Load a reactive .tac file and start it in the background."""
    source_path = Path(path_or_source)
    procedure_id = options.pop("procedure_id", source_path.stem)
    source_text = source_path.read_text(encoding="utf-8")
    running_procedure = RunningReactiveProcedure(
        source=source_text,
        procedure_id=procedure_id,
        source_file_path=str(source_path.resolve()),
        **options,
    )
    return running_procedure.start()


def _timer_fire_authorizer_backed_by(policy_gate: ReactivePolicyGate) -> TimerFireAuthorizer:
    def authorize_timer_fire_through_policy_gate(firing_record: dict) -> TimerFireAuthorization:
        gate_authorization = policy_gate.authorize_timer_firing(
            firing_record["rule_name"], firing_record["kind"]
        )
        return TimerFireAuthorization(
            allowed=gate_authorization.allowed,
            reason=gate_authorization.reason,
            denying_rule_id=gate_authorization.denying_rule_id,
        )

    return authorize_timer_fire_through_policy_gate
