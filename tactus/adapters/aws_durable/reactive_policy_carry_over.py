"""Carries a reactive inbox's policy history from one durable execution to the next.

A durable execution keeps its policy history in its own saved steps. A reactive inbox outlives
its executions: `tactus durable stop`, `clear-stop` and a new start begin a new execution on
the same inbox. Without carrying the history over, that restart would reset every rule over
the history, such as "at most three outbound messages a day".

So the inbox store keeps the policy events too:
- After each checkpoint that recorded policy events, the execution saves its whole policy
  history (older events dropped as the policy's longest window allows) in the store. This
  runs inside the checkpoint's step, so a replay does not save again.
- A new execution reads the saved events in its first step and restores them before the
  policy is installed, so its rules count what the earlier executions did. Reading them in a
  step keeps replays deterministic.

Policy layer fingerprints are not carried over: a new execution may run under a new policy,
as a redeploy intends. Its rules decide over the carried events.
"""

import json
import logging
import time
from typing import Any, Callable, Optional

from aws_durable_execution_sdk_python.config import StepConfig
from aws_durable_execution_sdk_python.retries import RetryPresets

from tactus.adapters.aws_durable.execution_context import DurableContextScope
from tactus.policy.durable_policy_history import POLICY_EVENT_RECORD_TYPE
from tactus.policy.policy_history_pruning import (
    DEFAULT_SAFETY_MARGIN_SECONDS,
    pruning_plan_for,
)

logger = logging.getLogger(__name__)

CARRIED_POLICY_HISTORY_STEP_NAME = "reactive_policy_history_carried_over"
# The carried events travel in a step result (256 KB) and a DynamoDB item (400 KB).
CARRIED_POLICY_HISTORY_BYTE_LIMIT = 180_000


def store_carries_policy_history(store: Any) -> bool:
    return callable(getattr(store, "load_carried_policy_history", None)) and callable(
        getattr(store, "save_carried_policy_history", None)
    )


def policy_events_of(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        dict(record)
        for record in records
        if isinstance(record, dict) and record.get("record_type") == POLICY_EVENT_RECORD_TYPE
    ]


def oldest_timestamp_worth_carrying(layered_decision_point: Any, now: float) -> Optional[int]:
    """Events older than this cannot change a decision; None when the policy has no bound."""
    if layered_decision_point is None:
        return None
    try:
        pruning_plan = pruning_plan_for(layered_decision_point)
    except Exception:
        logger.debug("Could not read the policy's temporal windows", exc_info=True)
        return None
    if not pruning_plan.pruning_is_enabled:
        return None
    return int(now - pruning_plan.longest_window_seconds - DEFAULT_SAFETY_MARGIN_SECONDS)


def policy_events_worth_carrying(
    policy_records: list[dict[str, Any]],
    layered_decision_point: Any,
    now: float,
    byte_limit: int = CARRIED_POLICY_HISTORY_BYTE_LIMIT,
) -> list[dict[str, Any]]:
    events = policy_events_of(policy_records)
    oldest_timestamp = oldest_timestamp_worth_carrying(layered_decision_point, now)
    if oldest_timestamp is not None:
        events = [event for event in events if int(event.get("timestamp", 0)) >= oldest_timestamp]
    dropped_for_size = 0
    while events and len(json.dumps(events, default=str)) > byte_limit:
        events.pop(0)
        dropped_for_size += 1
    if dropped_for_size:
        logger.warning(
            "[POLICY] Policy warning: the inbox keeps at most %d bytes of policy history for "
            "its next execution; the %d oldest events were dropped. Give every temporal "
            "condition a short `within` window to keep the history small.",
            byte_limit,
            dropped_for_size,
        )
    return events


def policy_history_saver_for(
    store: Any, procedure_id: str, clock: Callable[[], float] = time.time
) -> Callable[[Any, Any], None]:
    """The on_policy_events_recorded hook that saves the execution's history in the store.

    `clock` must be the clock the policy history is stamped with: real time.
    """

    def save_policy_history(runtime: Any, policy_history_storage: Any) -> None:
        try:
            store.save_carried_policy_history(
                policy_events_worth_carrying(
                    policy_history_storage.load_policy_events(procedure_id),
                    runtime.policy_decision_point,
                    clock(),
                )
            )
        except Exception:
            # The execution's own history is in its saved steps; only the carry-over is lost.
            logger.exception(
                "[POLICY] Could not save the policy history for the inbox's next execution"
            )

    return save_policy_history


def restore_carried_policy_history(
    scope: DurableContextScope, store: Any, runtime: Any, procedure_id: str
) -> int:
    """Read the inbox's saved policy events in a step and put them in the runtime's history."""

    step_ran_this_invocation: list[bool] = []

    def read_carried_policy_history(step_context: Any) -> dict[str, Any]:
        step_ran_this_invocation.append(True)
        return {"records": policy_events_of(store.load_carried_policy_history())}

    saved = scope.current_durable_context.step(
        read_carried_policy_history,
        name=CARRIED_POLICY_HISTORY_STEP_NAME,
        config=StepConfig(retry_strategy=RetryPresets.none()),
    )
    carried_records = [
        {**record, "run_id": runtime.run_id} for record in (saved or {}).get("records", [])
    ]
    if carried_records:
        runtime.storage_backend.append_replayed_records(
            [(procedure_id, record) for record in carried_records]
        )
        # Logged once per execution: a replay restores the same events without saying so again.
        log_level = logging.INFO if step_ran_this_invocation else logging.DEBUG
        logger.log(
            log_level,
            "[POLICY] Carried over %d policy events from earlier executions on this inbox",
            len(carried_records),
        )
    return len(carried_records)
