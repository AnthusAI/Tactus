"""Keeps Dogwood policy history and layer fingerprints in the durable execution.

A Lambda durable function is run again from the top each time it resumes, in a fresh
process, and every finished step returns its saved result without running its body. The
policy hooks live inside those bodies, so the history they recorded would be lost.

Two things are therefore saved as durable steps and need no outside storage:

- The policy history a checkpoint recorded is returned together with the checkpoint's
  result. When the checkpoint is replayed, its saved events are put back into the policy
  decision point, in order, with the integer timestamps they were recorded under.
- The policy layer fingerprints are saved in their own steps when the policy is installed.
  A resume under a different policy fails closed with PolicyChangedWhilePausedError unless
  the runtime accepts changed policy.
"""

import contextlib
import logging
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from aws_durable_execution_sdk_python.config import StepConfig
from aws_durable_execution_sdk_python.retries import RetryPresets

from tactus.adapters.aws_durable.execution_context import (
    DurableContextScope,
    DurableExecutionContext,
)
from tactus.adapters.memory import MemoryStorage
from tactus.core.runtime import TactusRuntime
from tactus.policy.decision_point import PolicyDecision, PolicyDeniedError
from tactus.policy.durable_policy_history import (
    POLICY_FINGERPRINTS_RECORD_TYPE,
    POLICY_EVENT_RECORD_TYPE,
    PolicyHistoryJournal,
)

logger = logging.getLogger(__name__)

POLICY_DELTA_MARKER_KEY = "__tactus_policy_delta__"
POLICY_DELTA_VALUE_KEY = "value"
POLICY_DENIAL_KEY = "policy_denial"
POLICY_FINGERPRINT_STEP_PREFIX = "policy_fingerprints"

RecordedPolicyRecord = Tuple[str, Dict[str, Any]]


class DurablePolicyHistoryStorage(MemoryStorage):
    """Storage whose fingerprint records are saved as durable steps.

    Policy events are kept in memory in the order they arrive, so that the events a
    checkpoint recorded can be carried out in that checkpoint's saved result.
    """

    def __init__(self, scope: DurableContextScope, runtime: TactusRuntime):
        super().__init__()
        self._scope = scope
        self._runtime = runtime
        self._records_in_arrival_order: List[RecordedPolicyRecord] = []
        self._fingerprint_appends_so_far = 0

    def record_count(self) -> int:
        return len(self._records_in_arrival_order)

    def records_since(self, record_count_before: int) -> List[RecordedPolicyRecord]:
        return list(self._records_in_arrival_order[record_count_before:])

    def append_policy_event(self, procedure_id: str, policy_event: Dict[str, Any]) -> None:
        if policy_event.get("record_type") == POLICY_FINGERPRINTS_RECORD_TYPE:
            self._save_fingerprints_durably(procedure_id, policy_event)
        self._append_without_saving(procedure_id, policy_event)

    def append_replayed_records(self, replayed_records: List[RecordedPolicyRecord]) -> None:
        for procedure_id, policy_record in replayed_records:
            self._append_without_saving(procedure_id, policy_record)

    def _append_without_saving(self, procedure_id: str, policy_record: Dict[str, Any]) -> None:
        super().append_policy_event(procedure_id, policy_record)
        self._records_in_arrival_order.append((procedure_id, dict(policy_record)))

    def _source_labels_by_layer(self) -> Dict[str, str]:
        return {
            layer_source.layer: layer_source.source_label
            for layer_source in getattr(self._runtime, "policy_layer_sources", [])
        }

    def _save_fingerprints_durably(
        self, procedure_id: str, fingerprints_record: Dict[str, Any]
    ) -> None:
        append_ordinal = self._fingerprint_appends_so_far
        self._fingerprint_appends_so_far += 1
        attempted_fingerprints = dict(fingerprints_record["fingerprints_by_layer"])
        step_ran_this_invocation: List[bool] = []

        def save_attempted_fingerprints(step_context: Any) -> Dict[str, Any]:
            step_ran_this_invocation.append(True)
            return {"fingerprints_by_layer": attempted_fingerprints}

        saved_record = self._scope.current_durable_context.step(
            save_attempted_fingerprints,
            name=f"{POLICY_FINGERPRINT_STEP_PREFIX}_{append_ordinal}",
            config=StepConfig(retry_strategy=RetryPresets.none()),
        )
        saved_fingerprints = dict(saved_record["fingerprints_by_layer"])
        if step_ran_this_invocation or saved_fingerprints == attempted_fingerprints:
            return
        self._require_changed_policy_to_be_accepted(
            procedure_id, fingerprints_record, saved_fingerprints, attempted_fingerprints
        )

    def _require_changed_policy_to_be_accepted(
        self,
        procedure_id: str,
        fingerprints_record: Dict[str, Any],
        previously_recorded_fingerprints: Dict[str, str],
        attempted_fingerprints: Dict[str, str],
    ) -> None:
        run_identifier = fingerprints_record.get("run_id")
        comparison_storage = MemoryStorage()
        comparison_storage.append_policy_event(
            procedure_id,
            {
                "record_type": POLICY_FINGERPRINTS_RECORD_TYPE,
                "run_id": run_identifier,
                "fingerprints_by_layer": previously_recorded_fingerprints,
            },
        )
        comparison_journal = PolicyHistoryJournal(comparison_storage, procedure_id, run_identifier)
        change_descriptions = comparison_journal.check_and_record_fingerprints(
            attempted_fingerprints,
            accept_changed_policy=bool(getattr(self._runtime, "accept_changed_policy", False)),
            source_labels_by_layer=self._source_labels_by_layer(),
        )
        for change_description in change_descriptions:
            logger.warning(
                "[POLICY] Policy warning: %s Resuming under the new policy.", change_description
            )


class DurablePolicyHistory:
    """Policy history of one durable invocation, tied to its runtime and storage."""

    def __init__(
        self,
        scope: DurableContextScope,
        runtime: TactusRuntime,
        on_policy_events_recorded: Optional[
            Callable[[TactusRuntime, "DurablePolicyHistoryStorage"], None]
        ] = None,
    ):
        self.runtime = runtime
        self.storage = DurablePolicyHistoryStorage(scope, runtime)
        self._on_policy_events_recorded = on_policy_events_recorded

    @contextlib.contextmanager
    def delta_recorder(self) -> Iterator[List[RecordedPolicyRecord]]:
        record_count_before = self.storage.record_count()
        delta_records: List[RecordedPolicyRecord] = []
        try:
            yield delta_records
        finally:
            delta_records.extend(self.storage.records_since(record_count_before))

    def restore_replayed_records(self, replayed_records: List[RecordedPolicyRecord]) -> None:
        policy_decision_point = self.runtime.policy_decision_point
        self.storage.append_replayed_records(replayed_records)
        if policy_decision_point is None:
            return
        policy_history_journal = getattr(policy_decision_point, "policy_history_journal", None)
        if policy_history_journal is None:
            return
        verdict_mismatches = policy_decision_point.restore(
            policy_history_journal.recorded_policy_events()
        )
        for verdict_mismatch in verdict_mismatches:
            logger.warning("[POLICY] Policy warning: %s", verdict_mismatch)

    def wrap_checkpoint_function(
        self, function_to_run: Callable[[], Any], function_ran_flag: List[bool]
    ) -> Callable[[], Any]:
        def run_and_attach_policy_delta() -> Any:
            function_ran_flag.append(True)
            policy_denial: Optional[Dict[str, Any]] = None
            checkpoint_result: Any = None
            with self.delta_recorder() as delta_records:
                try:
                    checkpoint_result = function_to_run()
                except PolicyDeniedError as policy_denied_error:
                    # A denial is a decision, not a failure: the step is saved with the denial
                    # and the events that led to it, so that a replay restores the denied
                    # request into the history and raises the same denial again.
                    policy_denial = {
                        "message": str(policy_denied_error),
                        "action_name": policy_denied_error.policy_decision.action_name,
                    }
            event_records = [
                [procedure_id, policy_record]
                for procedure_id, policy_record in delta_records
                if policy_record.get("record_type")
                in (POLICY_EVENT_RECORD_TYPE, POLICY_FINGERPRINTS_RECORD_TYPE)
            ]
            if event_records and self._on_policy_events_recorded is not None:
                # Runs inside the step body, so only when the step really runs, never on replay.
                self._on_policy_events_recorded(self.runtime, self.storage)
            if not event_records and policy_denial is None:
                return checkpoint_result
            saved_result: Dict[str, Any] = {
                POLICY_DELTA_MARKER_KEY: event_records,
                POLICY_DELTA_VALUE_KEY: checkpoint_result,
            }
            if policy_denial is not None:
                saved_result[POLICY_DENIAL_KEY] = policy_denial
            return saved_result

        return run_and_attach_policy_delta

    def unwrap_checkpoint_result(self, saved_result: Any, function_ran: bool) -> Any:
        if not isinstance(saved_result, dict) or POLICY_DELTA_MARKER_KEY not in saved_result:
            return saved_result
        if not function_ran:
            self.restore_replayed_records(
                [
                    (procedure_id, policy_record)
                    for procedure_id, policy_record in saved_result[POLICY_DELTA_MARKER_KEY]
                ]
            )
        policy_denial = saved_result.get(POLICY_DENIAL_KEY)
        if policy_denial is not None:
            raise saved_policy_denial(policy_denial)
        return saved_result[POLICY_DELTA_VALUE_KEY]


def saved_policy_denial(policy_denial: Dict[str, Any]) -> PolicyDeniedError:
    """The PolicyDeniedError a checkpoint raised, rebuilt from its saved message."""
    denial_message = str(policy_denial.get("message", "Denied by policy"))
    policy_denied_error = PolicyDeniedError(
        PolicyDecision(
            allowed=False,
            action_name=str(policy_denial.get("action_name", "")),
            reason=denial_message,
        )
    )
    policy_denied_error.args = (denial_message,)
    return policy_denied_error


class PolicyHistoryDurableExecutionContext(DurableExecutionContext):
    """Durable execution context that saves the policy history each checkpoint recorded."""

    def __init__(
        self,
        durable_context: Any,
        scope: DurableContextScope,
        policy_history: DurablePolicyHistory,
        **base_context_arguments: Any,
    ):
        super().__init__(durable_context, scope, **base_context_arguments)
        self.policy_history = policy_history

    def checkpoint(
        self,
        fn: Callable[[], Any],
        checkpoint_type: str,
        source_info: Optional[Dict[str, Any]] = None,
    ) -> Any:
        if self._durable_operation_depth > 0 or self.scope.pending_suspension is not None:
            return super().checkpoint(fn, checkpoint_type, source_info)
        function_ran_flag: List[bool] = []
        saved_result = super().checkpoint(
            self.policy_history.wrap_checkpoint_function(fn, function_ran_flag),
            checkpoint_type,
            source_info,
        )
        return self.policy_history.unwrap_checkpoint_result(saved_result, bool(function_ran_flag))


def policy_history_runtime_configurator(
    next_runtime_configurator: Optional[
        Callable[[TactusRuntime, DurableContextScope], None]
    ] = None,
    on_policy_events_recorded: Optional[
        Callable[[TactusRuntime, DurablePolicyHistoryStorage], None]
    ] = None,
) -> Callable[[TactusRuntime, DurableContextScope], None]:
    """Build a runtime configurator that keeps Dogwood policy history in the durable execution.

    `on_policy_events_recorded` is called after each checkpoint that recorded policy events,
    inside the checkpoint's step, so that a host can also keep the history outside the
    execution (a reactive inbox carries it over to its next execution).
    """

    def configure_runtime(runtime: TactusRuntime, scope: DurableContextScope) -> None:
        policy_history = DurablePolicyHistory(scope, runtime, on_policy_events_recorded)
        runtime.storage_backend = policy_history.storage

        def create_execution_context(**base_context_arguments: Any) -> DurableExecutionContext:
            base_context_arguments["storage_backend"] = (
                base_context_arguments.get("storage_backend") or policy_history.storage
            )
            return PolicyHistoryDurableExecutionContext(
                durable_context=scope.current_durable_context,
                scope=scope,
                policy_history=policy_history,
                **base_context_arguments,
            )

        runtime.execution_context_factory = create_execution_context
        if next_runtime_configurator is not None:
            next_runtime_configurator(runtime, scope)

    return configure_runtime
