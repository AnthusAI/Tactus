"""Mapping from Tactus checkpoint types to AWS durable operations.

Each strategy receives the durable execution context and the checkpoint request and
performs one durable operation. Later features register their own strategies on the
registry without touching the core mapping here.
"""

import logging
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from aws_durable_execution_sdk_python.config import StepConfig
from aws_durable_execution_sdk_python.retries import RetryPresets

from tactus.adapters.aws_durable.errors import (
    DurableOperationNotSupportedError,
    DurableStepPayloadTooLargeError,
)
from tactus.adapters.aws_durable.result_codec import (
    decode_checkpoint_result,
    encode_checkpoint_result,
    serialized_size_in_bytes,
)

logger = logging.getLogger(__name__)

PAYLOAD_WARNING_FRACTION = 0.9
PROCEDURE_CALL_CHECKPOINT_TYPE = "procedure_call"


@dataclass(frozen=True)
class CheckpointRequest:
    """One checkpoint call from the procedure, with its deterministic step name."""

    step_name: str
    checkpoint_type: str
    function_to_run: Callable[[], Any]
    source_info: Optional[Dict[str, Any]]

    @property
    def source_description(self) -> str:
        if not self.source_info:
            return "source location unknown"
        return f"{self.source_info.get('file')}:{self.source_info.get('line')}"


DurableOperationStrategy = Callable[[Any, CheckpointRequest], Any]


def check_payload_size(
    encoded_value: Any, request: CheckpointRequest, payload_limit_bytes: int
) -> None:
    """Raise a diagnostic naming the step when its result would not fit in one saved step."""
    payload_bytes = serialized_size_in_bytes(encoded_value)
    if payload_bytes > payload_limit_bytes:
        raise DurableStepPayloadTooLargeError(
            request.step_name,
            request.checkpoint_type,
            payload_bytes,
            payload_limit_bytes,
            request.source_description,
        )
    if payload_bytes > payload_limit_bytes * PAYLOAD_WARNING_FRACTION:
        logger.warning(
            "Durable step '%s' result is %s bytes, close to the %s-byte limit",
            request.step_name,
            f"{payload_bytes:,}",
            f"{payload_limit_bytes:,}",
        )


def run_as_durable_step(execution_context: Any, request: CheckpointRequest) -> Any:
    """Run the checkpoint function once as a saved step and return its saved result."""

    def step_body(step_context: Any) -> Any:
        with execution_context.inside_durable_operation():
            raw_result = request.function_to_run()
        encoded_result = encode_checkpoint_result(
            raw_result, request.step_name, request.checkpoint_type
        )
        check_payload_size(encoded_result, request, execution_context.payload_limit_bytes)
        return encoded_result

    saved_result = execution_context.durable_context.step(
        step_body,
        name=request.step_name,
        config=StepConfig(retry_strategy=RetryPresets.none()),
    )
    return decode_checkpoint_result(saved_result)


def run_as_durable_child_context(execution_context: Any, request: CheckpointRequest) -> Any:
    """Run an in-process sub-procedure inside a child context replayed with its parent."""

    def child_body(child_durable_context: Any) -> Any:
        with execution_context.scope.entered(child_durable_context):
            with execution_context.inside_durable_operation():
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


def refuse_unsupported_operation(execution_context: Any, request: CheckpointRequest) -> Any:
    raise DurableOperationNotSupportedError(request.step_name, request.checkpoint_type)


class DurableOperationRegistry:
    """Looks up the durable strategy for a checkpoint type.

    Exact matches win over prefixes, and a later registration replaces an earlier one.
    """

    def __init__(self, default_strategy: DurableOperationStrategy = run_as_durable_step):
        self.default_strategy = default_strategy
        self._exact_strategies: Dict[str, DurableOperationStrategy] = {}
        self._prefix_strategies: List[Tuple[str, DurableOperationStrategy]] = []

    def register_exact(self, checkpoint_type: str, strategy: DurableOperationStrategy) -> None:
        self._exact_strategies[checkpoint_type] = strategy

    def register_prefix(
        self, checkpoint_type_prefix: str, strategy: DurableOperationStrategy
    ) -> None:
        self._prefix_strategies.insert(0, (checkpoint_type_prefix, strategy))

    def strategy_for(self, checkpoint_type: str) -> DurableOperationStrategy:
        if checkpoint_type in self._exact_strategies:
            return self._exact_strategies[checkpoint_type]
        for prefix, strategy in self._prefix_strategies:
            if checkpoint_type.startswith(prefix):
                return strategy
        return self.default_strategy


def build_default_operation_registry(
    approval_dispatcher: Optional[Any] = None,
) -> DurableOperationRegistry:
    """Steps for ordinary checkpoints, child contexts for sub-procedures, callbacks for
    human interactions, waits for scheduled continuations and invokes for child waits."""
    from tactus.adapters.aws_durable.child_waits import external_children_strategy
    from tactus.adapters.aws_durable.human_callbacks import HumanCallbackStrategy
    from tactus.adapters.aws_durable.scheduled_waits import scheduled_continuation_strategy

    registry = DurableOperationRegistry()
    registry.register_exact(PROCEDURE_CALL_CHECKPOINT_TYPE, run_as_durable_child_context)
    registry.register_prefix("hitl_", HumanCallbackStrategy(approval_dispatcher))
    registry.register_exact("external_children_wait", external_children_strategy)
    registry.register_exact("scheduled_continuation", scheduled_continuation_strategy)
    return registry
