"""Procedure.defer as a durable wait until resume_at."""

import math
from datetime import datetime, timezone
from typing import Any, Dict

from aws_durable_execution_sdk_python.config import Duration, StepConfig
from aws_durable_execution_sdk_python.retries import RetryPresets

from tactus.adapters.aws_durable.operations import CheckpointRequest
from tactus.adapters.aws_durable.suspension_errors import ScheduledContinuationConflictError
from tactus.core.exceptions import ProcedureWaitingForTime

MINIMUM_DURABLE_WAIT_SECONDS = 1


def read_scheduled_continuation_request(request: CheckpointRequest) -> Dict[str, Any]:
    """Run the checkpoint function only to learn the normalized continuation request."""
    try:
        completion = request.function_to_run()
    except ProcedureWaitingForTime as waiting:
        return dict(waiting.request)
    return {key: completion[key] for key in ("key", "resume_at", "reason")}


def seconds_until(resume_at_text: str, now: datetime) -> int:
    resume_at = datetime.fromisoformat(resume_at_text.replace("Z", "+00:00")).astimezone(
        timezone.utc
    )
    remaining_seconds = (resume_at - now).total_seconds()
    if remaining_seconds <= 0:
        return 0
    return max(MINIMUM_DURABLE_WAIT_SECONDS, math.ceil(remaining_seconds))


def scheduled_continuation_strategy(
    execution_context: Any, request: CheckpointRequest
) -> Dict[str, Any]:
    """Record the request and the wait length once, then wait for that long.

    The first execution saves the request and the number of seconds to wait in a step, so
    every replay reaches the same wait (or the same skip) whatever the clock says, and a
    replay that supplies a different request fails closed.
    """
    supplied_request = read_scheduled_continuation_request(request)

    def record_continuation(step_context: Any) -> Dict[str, Any]:
        wait_seconds = seconds_until(supplied_request["resume_at"], execution_context._now())
        return {"request": supplied_request, "wait_seconds": wait_seconds}

    recorded = execution_context.durable_context.step(
        record_continuation,
        name=f"{request.step_name}_request",
        config=StepConfig(retry_strategy=RetryPresets.none()),
    )
    recorded_request = recorded["request"]
    if recorded_request != supplied_request:
        raise ScheduledContinuationConflictError(
            request.step_name, recorded_request, supplied_request
        )

    if recorded["wait_seconds"] > 0:
        execution_context.durable_context.wait(
            Duration.from_seconds(recorded["wait_seconds"]), name=request.step_name
        )
    return {"completed": True, **recorded_request}
