"""Entry points that run a reactive Tactus procedure inside an AWS Lambda durable execution."""

import datetime
import functools
import logging
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Union

from aws_durable_execution_sdk_python import durable_execution

from tactus.adapters.aws_durable.bridge import run_coroutine_to_completion
from tactus.adapters.aws_durable.errors import (
    AWS_DURABLE_STEP_PAYLOAD_LIMIT_BYTES,
    DurableProcedureFailedError,
)
from tactus.adapters.aws_durable.execution_context import DurableContextScope
from tactus.adapters.aws_durable.operations import (
    DurableOperationRegistry,
    build_default_operation_registry,
)
from tactus.adapters.aws_durable.policy_history import policy_history_runtime_configurator
from tactus.adapters.aws_durable.reactive_event_loop import DurableReactiveEventLoop
from tactus.adapters.aws_durable.reactive_inbox import DurableInbox, StoreBackedOutbox
from tactus.adapters.aws_durable.reactive_policy_carry_over import (
    policy_history_saver_for,
    restore_carried_policy_history,
    store_carries_policy_history,
)
from tactus.adapters.aws_durable.reactive_outbound_sinks import (
    DurableOutboundSink,
    DurableOutboxDispatcher,
)
from tactus.adapters.aws_durable.reactive_session import (
    REACTIVE_HANDLER_CHECKPOINT_TYPE,
    REACTIVE_WAKE_CALLBACK_NAME_PREFIX,
    DecisionClock,
    DurableReactivePolicyGate,
    ReactiveDurableSession,
    run_reactive_handler_in_child_context,
)
from tactus.adapters.memory import MemoryStorage
from tactus.core.registry import OUTBOX_EVENT_SOURCE, SEND_DENIED_EVENT_KIND
from tactus.core.runtime import TactusRuntime
from tactus.reactive.event_loop import ReactiveSessionState
from tactus.reactive.timer_cursor_store import MemoryTimerCursorStore
from tactus.reactive.timer_fire_hook import TimerFireAuthorization

logger = logging.getLogger(__name__)

RuntimeConfigurator = Callable[[TactusRuntime, DurableContextScope], None]


def register_reactive_operations(operation_registry: DurableOperationRegistry) -> None:
    operation_registry.register_exact(
        REACTIVE_HANDLER_CHECKPOINT_TYPE, run_reactive_handler_in_child_context
    )


def timer_fire_authorizer_backed_by(policy_gate: DurableReactivePolicyGate) -> Callable:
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


def build_reactive_durable_session(
    scope: DurableContextScope,
    store: Any,
    sink: DurableOutboundSink,
    clock: Callable[[], float],
    delivery_attempts: int,
    delivery_retry_delay_seconds: float,
) -> tuple[ReactiveDurableSession, ReactiveSessionState]:
    decision_clock = DecisionClock(clock())
    inbox = DurableInbox(store, clock=decision_clock)
    policy_gate = DurableReactivePolicyGate()

    def put_outbox_denial_event(denied_message: dict[str, Any], authorization: Any) -> None:
        inbox.put(
            {
                "source": OUTBOX_EVENT_SOURCE,
                "kind": SEND_DENIED_EVENT_KIND,
                "id": f"outbox-denied-{denied_message['id']}",
                "channel": denied_message["channel"],
                "message_id": denied_message["id"],
                "to": denied_message.get("to"),
                "denying_rule_id": authorization.denying_rule_id,
                "reason": authorization.reason,
                "received_at": datetime.datetime.fromtimestamp(
                    decision_clock(), datetime.timezone.utc
                ).isoformat(),
            }
        )

    dispatcher = DurableOutboxDispatcher(
        outbox=StoreBackedOutbox(store),
        sink=sink,
        clock=decision_clock,
        authorize_before_dispatch=policy_gate.authorize_outbox_dispatch,
        on_denied_send=put_outbox_denial_event,
        on_dispatched_send=policy_gate.record_outbox_dispatched,
        delivery_attempts=delivery_attempts,
        delivery_retry_delay_seconds=delivery_retry_delay_seconds,
    )
    durable_session = ReactiveDurableSession(
        scope=scope,
        store=store,
        inbox=inbox,
        dispatcher=dispatcher,
        decision_clock=decision_clock,
        read_real_time=clock,
        wake_callback_name_prefix=REACTIVE_WAKE_CALLBACK_NAME_PREFIX,
    )
    session_state = ReactiveSessionState(
        inbox=inbox,
        outbox_dispatcher=dispatcher,
        policy_gate=policy_gate,
        procedure_clock=decision_clock,
        authorize_timer_fire=timer_fire_authorizer_backed_by(policy_gate),
        timer_cursor_store=MemoryTimerCursorStore(),
        event_loop_factory=functools.partial(
            DurableReactiveEventLoop, durable_session=durable_session
        ),
    )
    return durable_session, session_state


def capture_execution_context_configurator(
    durable_session: ReactiveDurableSession,
    next_runtime_configurator: Optional[RuntimeConfigurator] = None,
) -> RuntimeConfigurator:
    """Remember the runtime's own execution context so the loop can checkpoint through it."""

    def configure_runtime(runtime: TactusRuntime, scope: DurableContextScope) -> None:
        original_factory = runtime.execution_context_factory

        def create_and_remember_execution_context(**context_arguments: Any) -> Any:
            execution_context = original_factory(**context_arguments)
            if durable_session.execution_context is None:
                durable_session.execution_context = execution_context
            return execution_context

        runtime.execution_context_factory = create_and_remember_execution_context
        if next_runtime_configurator is not None:
            next_runtime_configurator(runtime, scope)

    return configure_runtime


def run_reactive_procedure_durably(
    source: str,
    durable_context: Any,
    *,
    store: Any,
    sink: DurableOutboundSink,
    clock: Callable[[], float] = time.time,
    procedure_id: str = "durable-reactive-procedure",
    source_file_path: Optional[str] = None,
    operation_registry: Optional[DurableOperationRegistry] = None,
    payload_limit_bytes: int = AWS_DURABLE_STEP_PAYLOAD_LIMIT_BYTES,
    runtime_configurator: Optional[RuntimeConfigurator] = None,
    runtime_options: Optional[Dict[str, Any]] = None,
    delivery_attempts: int = 3,
    delivery_retry_delay_seconds: float = 30.0,
    carry_policy_history_across_executions: bool = True,
) -> Any:
    """Run reactive Lua procedure source under a DurableContext until the store says stop.

    The result is the loop's summary: counts of handled, unmatched and failed events and of
    fired and denied timers. A durable suspension ends the invocation, as for any procedure.

    With `carry_policy_history_across_executions` (the default), the store keeps the policy
    history, so a new execution on the same inbox counts what earlier ones did: a stop and a
    restart does not reset a rule such as "three messages a day".
    """
    registry = operation_registry or build_default_operation_registry()
    register_reactive_operations(registry)
    scope = DurableContextScope(durable_context, registry, payload_limit_bytes)
    durable_session, session_state = build_reactive_durable_session(
        scope, store, sink, clock, delivery_attempts, delivery_retry_delay_seconds
    )
    runtime = TactusRuntime(
        procedure_id=procedure_id,
        storage_backend=MemoryStorage(),
        execution_context_factory=scope.execution_context_factory(),
        source_file_path=source_file_path,
        reactive_session_state=session_state,
        **(runtime_options or {}),
    )
    carries_policy_history = carry_policy_history_across_executions
    if carries_policy_history and not store_carries_policy_history(store):
        logger.warning(
            "[POLICY] Policy warning: this inbox store cannot keep policy history, so each "
            "new execution starts its rules over the history from nothing."
        )
        carries_policy_history = False
    configurator = policy_history_runtime_configurator(
        capture_execution_context_configurator(durable_session, runtime_configurator),
        on_policy_events_recorded=(
            policy_history_saver_for(store, procedure_id) if carries_policy_history else None
        ),
    )
    configurator(runtime, scope)
    if carries_policy_history:
        restore_carried_policy_history(scope, store, runtime, procedure_id)

    execution_result = run_coroutine_to_completion(
        lambda: runtime.execute(source=source, context={}, format="lua")
    )
    scope.raise_if_suspended()

    if not execution_result.get("success"):
        failure_description = execution_result.get("error") or execution_result.get("status")
        raise DurableProcedureFailedError(
            f"Reactive procedure '{procedure_id}' did not complete: {failure_description}"
        )
    return {**execution_result.get("result", {}), "stopped": durable_session.stop_observed}


def create_reactive_durable_handler(
    procedure_source_or_path: Union[str, Path],
    *,
    store: Any,
    sink: DurableOutboundSink,
    procedure_id: Optional[str] = None,
    source_file_path: Optional[str] = None,
    **run_options: Any,
) -> Callable[[Any, Any], Any]:
    """Build a Lambda handler wrapped by the SDK's durable_execution decorator.

    A Path is read as the procedure file; a string is used as the procedure source. The
    invocation event is ignored: a reactive procedure takes no input, and its events come
    from the store.
    """
    if isinstance(procedure_source_or_path, Path):
        source_file_path = str(procedure_source_or_path.resolve())
        source = procedure_source_or_path.read_text()
        procedure_id = procedure_id or procedure_source_or_path.stem
    else:
        source = procedure_source_or_path

    @durable_execution
    def handler(event: Any, durable_context: Any) -> Any:
        return run_reactive_procedure_durably(
            source,
            durable_context,
            store=store,
            sink=sink,
            procedure_id=procedure_id or "durable-reactive-procedure",
            source_file_path=source_file_path,
            **run_options,
        )

    return handler
