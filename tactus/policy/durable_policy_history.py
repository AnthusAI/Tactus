"""
Keeps a run's policy history in the run's storage, so that a paused run
resumes with the history it had.

Every request and outcome the layered decision point sees is appended to
storage as it happens. A run that resumes reads its own events back, checks
that every policy layer is the one the run started under, and rebuilds each
layer's history before any action is decided. Events belong to a run
identifier, the same way checkpoints do: a run only ever restores the events
it wrote itself.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from typing import Any, Mapping, Optional, Sequence

from tactus.policy.decision_point import (
    PolicyConfigurationError,
    PolicyEvent,
    RecordedPolicyEvent,
)

logger = logging.getLogger(__name__)

POLICY_EVENT_RECORD_TYPE = "policy_event"
POLICY_FINGERPRINTS_RECORD_TYPE = "policy_fingerprints"
STORAGE_METHOD_NAMES_FOR_POLICY_HISTORY = ("append_policy_event", "load_policy_events")


class PolicyChangedWhilePausedError(PolicyConfigurationError):
    pass


def policy_fingerprint(policy_source: str) -> str:
    return "sha256:" + hashlib.sha256(policy_source.encode("utf-8")).hexdigest()


def storage_backend_keeps_policy_history(storage_backend: Any) -> bool:
    return all(
        callable(getattr(storage_backend, method_name, None))
        for method_name in STORAGE_METHOD_NAMES_FOR_POLICY_HISTORY
    )


def require_storage_backend_that_keeps_policy_history(storage_backend: Any) -> None:
    if storage_backend_keeps_policy_history(storage_backend):
        return
    raise PolicyConfigurationError(
        [
            f"the storage backend {type(storage_backend).__name__} cannot keep a policy "
            "history, so a procedure with a policy cannot run on it. Add "
            "append_policy_event and load_policy_events to the backend."
        ]
    )


def json_compatible(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


def policy_event_record(
    policy_event: PolicyEvent,
    *,
    run_identifier: Optional[str],
    timestamp: int,
    verdicts_by_layer: Mapping[str, str],
    deciding_rules_by_layer: Optional[Mapping[str, Sequence[str]]] = None,
) -> dict[str, Any]:
    record = json_compatible(
        {
            "record_type": POLICY_EVENT_RECORD_TYPE,
            "run_id": run_identifier,
            "timestamp": timestamp,
            "kind": policy_event.kind,
            "action_group": policy_event.action_group,
            "action_name": policy_event.action_name,
            "agent_name": policy_event.agent_name,
            "input": dict(policy_event.input_arguments or {}),
            "output": dict(policy_event.output_values or {}),
            "procedure_name": policy_event.procedure_name,
            "call_depth": policy_event.call_depth,
            "verdicts_by_layer": dict(verdicts_by_layer),
        }
    )
    if deciding_rules_by_layer:
        record["deciding_rules_by_layer"] = {
            layer: list(rule_identifiers)
            for layer, rule_identifiers in deciding_rules_by_layer.items()
        }
    return record


def recorded_policy_event_from_record(record: Mapping[str, Any]) -> RecordedPolicyEvent:
    return RecordedPolicyEvent(
        event=PolicyEvent(
            kind=record["kind"],
            action_name=record["action_name"],
            agent_name=record.get("agent_name") or "",
            action_group=record["action_group"],
            input_arguments=record.get("input") or {},
            output_values=record.get("output") or {},
            procedure_name=record.get("procedure_name"),
            call_depth=record.get("call_depth"),
        ),
        timestamp=int(record["timestamp"]),
        recorded_verdicts_by_layer=dict(record.get("verdicts_by_layer") or {}),
    )


def whole_seconds_now() -> int:
    return int(time.time())


class PolicyHistoryJournal:
    def __init__(
        self,
        storage_backend: Any,
        procedure_identifier: str,
        run_identifier: Optional[str],
        *,
        whole_seconds_clock=whole_seconds_now,
    ):
        require_storage_backend_that_keeps_policy_history(storage_backend)
        self._storage_backend = storage_backend
        self._procedure_identifier = procedure_identifier
        self._run_identifier = run_identifier
        self._whole_seconds_clock = whole_seconds_clock

    @property
    def run_identifier(self) -> Optional[str]:
        return self._run_identifier

    def _records_of_this_run(self) -> list[Mapping[str, Any]]:
        return [
            record
            for record in self._storage_backend.load_policy_events(self._procedure_identifier)
            if isinstance(record, Mapping) and record.get("run_id") == self._run_identifier
        ]

    def append_policy_event(
        self,
        policy_event: PolicyEvent,
        verdicts_by_layer: Mapping[str, str],
        *,
        deciding_rules_by_layer: Optional[Mapping[str, Sequence[str]]] = None,
    ) -> None:
        self._storage_backend.append_policy_event(
            self._procedure_identifier,
            policy_event_record(
                policy_event,
                run_identifier=self._run_identifier,
                timestamp=self._whole_seconds_clock(),
                verdicts_by_layer=verdicts_by_layer,
                deciding_rules_by_layer=deciding_rules_by_layer,
            ),
        )

    @property
    def can_compact(self) -> bool:
        return callable(getattr(self._storage_backend, "compact_policy_events", None))

    def compact_events_older_than(self, oldest_timestamp_to_keep: int) -> int:
        """Drop this run's policy events older than the timestamp; fingerprints and other runs stay."""
        if not self.can_compact:
            return 0
        run_identifier = self._run_identifier

        def keep_record(record: Mapping[str, Any]) -> bool:
            if not isinstance(record, Mapping) or record.get("run_id") != run_identifier:
                return True
            if record.get("record_type") != POLICY_EVENT_RECORD_TYPE:
                return True
            return int(record.get("timestamp", 0)) >= oldest_timestamp_to_keep

        return self._storage_backend.compact_policy_events(self._procedure_identifier, keep_record)

    def recorded_policy_events(self) -> list[RecordedPolicyEvent]:
        return [
            recorded_policy_event_from_record(record)
            for record in self._records_of_this_run()
            if record.get("record_type") == POLICY_EVENT_RECORD_TYPE
        ]

    def recorded_fingerprints_by_layer(self) -> dict[str, str]:
        fingerprints_by_layer: dict[str, str] = {}
        for record in self._records_of_this_run():
            if record.get("record_type") == POLICY_FINGERPRINTS_RECORD_TYPE:
                fingerprints_by_layer.update(record.get("fingerprints_by_layer") or {})
        return fingerprints_by_layer

    def append_fingerprints(self, fingerprints_by_layer: Mapping[str, str]) -> None:
        self._storage_backend.append_policy_event(
            self._procedure_identifier,
            {
                "record_type": POLICY_FINGERPRINTS_RECORD_TYPE,
                "run_id": self._run_identifier,
                "timestamp": self._whole_seconds_clock(),
                "fingerprints_by_layer": dict(fingerprints_by_layer),
            },
        )

    def check_and_record_fingerprints(
        self,
        fingerprints_by_layer: Mapping[str, str],
        *,
        accept_changed_policy: bool,
        source_labels_by_layer: Mapping[str, str],
        fingerprints_cover_every_top_level_layer: bool = True,
    ) -> list[str]:
        recorded_fingerprints_by_layer = self.recorded_fingerprints_by_layer()
        changed_layers = [
            layer
            for layer, fingerprint in fingerprints_by_layer.items()
            if layer in recorded_fingerprints_by_layer
            and recorded_fingerprints_by_layer[layer] != fingerprint
        ]
        removed_layers = [
            layer
            for layer in recorded_fingerprints_by_layer
            if layer not in fingerprints_by_layer
            and self._layer_is_top_level(layer)
            and fingerprints_cover_every_top_level_layer
        ]
        added_layers = [
            layer
            for layer in fingerprints_by_layer
            if layer not in recorded_fingerprints_by_layer
            and recorded_fingerprints_by_layer
            and self._layer_is_top_level(layer)
            and fingerprints_cover_every_top_level_layer
        ]
        change_descriptions = (
            [f"The {layer} policy changed while this run was paused." for layer in changed_layers]
            + [
                f"The {layer} policy was removed while this run was paused."
                for layer in removed_layers
            ]
            + [f"The {layer} policy was added while this run was paused." for layer in added_layers]
        )
        if change_descriptions and not accept_changed_policy:
            changed_layer = (changed_layers or added_layers or removed_layers)[0]
            raise PolicyChangedWhilePausedError(
                [
                    *change_descriptions,
                    "The run started under a different policy and does not resume under a "
                    "new one. Use --accept-changed-policy to resume under the new policy.",
                ],
                source_label=source_labels_by_layer.get(changed_layer, ""),
            )
        fingerprints_to_record = {
            layer: fingerprint
            for layer, fingerprint in fingerprints_by_layer.items()
            if recorded_fingerprints_by_layer.get(layer) != fingerprint
        }
        if fingerprints_to_record:
            self.append_fingerprints(fingerprints_to_record)
        return change_descriptions

    @staticmethod
    def _layer_is_top_level(layer: str) -> bool:
        return "(" not in layer


def restore_layered_history_from_journal(
    layered_decision_point: Any,
    policy_history_journal: PolicyHistoryJournal,
    *,
    fingerprints_by_layer: Mapping[str, str],
    source_labels_by_layer: Mapping[str, str],
    accept_changed_policy: bool,
    policy_changes_are_between_runs: bool = False,
    session_ran_before: bool = False,
) -> Sequence[str]:
    if session_ran_before and not policy_history_journal.recorded_fingerprints_by_layer():
        logger.warning(
            "[POLICY] Policy warning: This session's earlier runs ran without a policy, so "
            "nothing they did is in the policy history. Rules over the history (for example "
            "'formerly within 24h') do not see those actions; they count from this run on."
        )
    change_descriptions = policy_history_journal.check_and_record_fingerprints(
        fingerprints_by_layer,
        accept_changed_policy=accept_changed_policy,
        source_labels_by_layer=source_labels_by_layer,
    )
    for change_description in change_descriptions:
        if policy_changes_are_between_runs:
            logger.warning(
                "[POLICY] Policy warning: %s This run uses the new policy.",
                change_description.replace(
                    "while this run was paused", "since this session's last run"
                ),
            )
        else:
            logger.warning(
                "[POLICY] Policy warning: %s Resuming under the new policy.", change_description
            )
    recorded_policy_events = policy_history_journal.recorded_policy_events()
    if not recorded_policy_events:
        return []
    verdict_mismatches = layered_decision_point.restore(recorded_policy_events)
    # The policy change is recorded with the first run that sees it, so the history's old
    # verdicts are reported once, not again on every later run.
    for verdict_mismatch in verdict_mismatches if change_descriptions else []:
        logger.warning("[POLICY] Policy warning: %s", verdict_mismatch)
    logger.info(
        "[POLICY] Restored %d policy events recorded by earlier runs", len(recorded_policy_events)
    )
    return verdict_mismatches
