"""Objects shared by one invocation of a reactive durable execution."""

import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from tactus.adapters.aws_durable.execution_context import DurableContextScope
from tactus.adapters.aws_durable.operations import CheckpointRequest
from tactus.adapters.aws_durable.reactive_inbox import DurableInbox
from tactus.adapters.aws_durable.reactive_outbound_sinks import DurableOutboxDispatcher
from tactus.adapters.aws_durable.reactive_store import DurableInboxStore
from tactus.adapters.aws_durable.result_codec import (
    decode_checkpoint_result,
    encode_checkpoint_result,
)
from tactus.adapters.aws_durable.operations import check_payload_size
from tactus.reactive.policy_gate import ReactivePolicyGate

REACTIVE_HANDLER_CHECKPOINT_TYPE = "reactive_handler"
REACTIVE_OBSERVE_CHECKPOINT_TYPE = "reactive_observe"
REACTIVE_SESSION_START_CHECKPOINT_TYPE = "reactive_session_start"
REACTIVE_WAKE_REGISTER_CHECKPOINT_TYPE = "reactive_wake_register"
REACTIVE_OUTBOX_DRAIN_CHECKPOINT_TYPE = "reactive_outbox_drain"
REACTIVE_WAKE_CALLBACK_NAME_PREFIX = "reactive_wake"


class DecisionClock:
    """The procedure clock of a durable execution: it only moves when a decision is recorded.

    Every reading of real time is taken once, inside a saved step. The loop then sets this
    clock from the saved value, so a replay sees the same times as the first run and makes
    the same scheduling decisions.
    """

    def __init__(self, initial_epoch_seconds: float):
        self._epoch_seconds = initial_epoch_seconds
        self._lock = threading.Lock()

    def set(self, epoch_seconds: float) -> None:
        with self._lock:
            self._epoch_seconds = epoch_seconds

    def __call__(self) -> float:
        with self._lock:
            return self._epoch_seconds


class DurableReactivePolicyGate(ReactivePolicyGate):
    """The policy gate without the background history pruner.

    Pruning rebuilds the policy history on a timer thread, which has no place in a function
    that is replayed from saved steps. The history is bounded by the execution's own limits.
    """

    def attach(self, layered_decision_point: Optional[Any]) -> None:
        with self._lock:
            self._layered_decision_point = layered_decision_point


@dataclass
class ReactiveDurableSession:
    """What the durable event loop needs besides the runtime's own session state."""

    scope: DurableContextScope
    store: DurableInboxStore
    inbox: DurableInbox
    dispatcher: DurableOutboxDispatcher
    decision_clock: DecisionClock
    read_real_time: Callable[[], float]
    execution_context: Optional[Any] = None
    wake_callback_name_prefix: str = REACTIVE_WAKE_CALLBACK_NAME_PREFIX
    idle_cycle_count: int = 0
    next_outbox_due_epoch_seconds: Optional[float] = None
    last_registered_callback_id: Optional[str] = None
    stop_observed: bool = field(default=False)


def run_reactive_handler_in_child_context(
    execution_context: Any, request: CheckpointRequest
) -> Any:
    """Durable strategy for one event or timer handler.

    The handler runs as a child context of the execution. The context's operations belong to
    the handler alone, and once it has returned, replay takes its small saved result instead of
    walking those operations again.
    """

    def child_body(child_durable_context: Any) -> Any:
        with execution_context.inside_child_durable_context(child_durable_context):
            raw_result = request.function_to_run()
        encoded_result = encode_checkpoint_result(
            raw_result, request.step_name, request.checkpoint_type
        )
        check_payload_size(encoded_result, request, execution_context.payload_limit_bytes)
        return encoded_result

    saved_result = execution_context.durable_context.run_in_child_context(
        child_body, name=request.step_name
    )
    return decode_checkpoint_result(saved_result)
