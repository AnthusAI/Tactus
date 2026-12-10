"""Procedure.await_children as durable invokes of external durable children.

Each child reference is a table with a required id. The id names the function to invoke
unless the reference has a function_name, and an optional payload is sent as its input.
"""

from typing import Any, Dict, List

from aws_durable_execution_sdk_python.config import (
    CompletionConfig,
    ParallelConfig,
    StepConfig,
)
from aws_durable_execution_sdk_python.exceptions import InvokeError
from aws_durable_execution_sdk_python.retries import RetryPresets

from tactus.adapters.aws_durable.operations import CheckpointRequest, check_payload_size
from tactus.adapters.aws_durable.suspension_errors import ExternalChildWaitConflictError
from tactus.core.execution_context import BaseExecutionContext

CHILD_SUCCEEDED_STATUS = "succeeded"
CHILD_FAILED_STATUS = "failed"
CHILD_PENDING_STATUS = "pending"


class CapturedChildWait(Exception):
    """Carries the normalized child wait request out of the checkpoint function."""

    def __init__(self, normalized_request: Dict[str, Any]):
        self.normalized_request = normalized_request
        super().__init__("child wait request captured")


def read_child_wait_request(execution_context: Any, request: CheckpointRequest) -> Dict[str, Any]:
    """Run the checkpoint function only far enough to learn the normalized wait request."""

    def capture(normalized_request: Dict[str, Any]) -> Any:
        raise CapturedChildWait(normalized_request)

    previous_resolver = execution_context.child_wait_resolver
    execution_context.child_wait_resolver = capture
    try:
        request.function_to_run()
    except CapturedChildWait as captured:
        return captured.normalized_request
    finally:
        execution_context.child_wait_resolver = previous_resolver
    raise RuntimeError(f"Durable step '{request.step_name}' did not request a child wait")


def invoke_child_as_snapshot(
    child_durable_context: Any, child_reference: Dict[str, Any], operation_name: str
) -> Dict[str, Any]:
    function_name = child_reference.get("function_name") or child_reference["id"]
    try:
        child_result = child_durable_context.invoke(
            function_name, child_reference.get("payload", {}), name=operation_name
        )
    except InvokeError as invoke_error:
        return {
            "id": child_reference["id"],
            "terminal": True,
            "status": CHILD_FAILED_STATUS,
            "error": str(invoke_error),
        }
    return {
        "id": child_reference["id"],
        "terminal": True,
        "status": CHILD_SUCCEEDED_STATUS,
        "result": child_result,
    }


def snapshots_from_batch(normalized_request: Dict[str, Any], batch_result: Any) -> List[dict]:
    snapshot_by_index = {
        item.index: item.result for item in batch_result.succeeded() if item.result is not None
    }
    snapshots = []
    for index, child_reference in enumerate(normalized_request["children"]):
        snapshots.append(
            snapshot_by_index.get(
                index,
                {
                    "id": child_reference["id"],
                    "terminal": False,
                    "status": CHILD_PENDING_STATUS,
                },
            )
        )
    return snapshots


def external_children_strategy(
    execution_context: Any, request: CheckpointRequest
) -> Dict[str, Any]:
    """Invoke the children concurrently and return when all, or any one, is terminal."""
    supplied_request = read_child_wait_request(execution_context, request)

    def record_child_wait(step_context: Any) -> Dict[str, Any]:
        return supplied_request

    recorded_request = execution_context.durable_context.step(
        record_child_wait,
        name=f"{request.step_name}_request",
        config=StepConfig(retry_strategy=RetryPresets.none()),
    )
    if recorded_request != supplied_request:
        raise ExternalChildWaitConflictError(request.step_name, recorded_request, supplied_request)

    mode = recorded_request["mode"]

    def child_branch(index: int, child_reference: Dict[str, Any]):
        def run_branch(child_durable_context: Any) -> Dict[str, Any]:
            return invoke_child_as_snapshot(
                child_durable_context, child_reference, f"{request.step_name}_child_{index}"
            )

        return run_branch

    completion_config = (
        CompletionConfig.all_completed() if mode == "all" else CompletionConfig.first_successful()
    )
    batch_result = execution_context.durable_context.parallel(
        [
            child_branch(index, child_reference)
            for index, child_reference in enumerate(recorded_request["children"])
        ],
        name=f"{request.step_name}_children",
        config=ParallelConfig(completion_config=completion_config),
    )

    snapshots = snapshots_from_batch(recorded_request, batch_result)
    normalized_snapshots = BaseExecutionContext._normalize_child_wait_resolution(
        recorded_request, {"children": snapshots, "complete": True}
    )
    resolved = {"children": normalized_snapshots, "complete": True}
    check_payload_size(resolved, request, execution_context.payload_limit_bytes)
    return resolved
