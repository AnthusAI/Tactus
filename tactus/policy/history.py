"""
Per-run action history and the history facts derived from it.

The broker records the outcome of every action it decides. History-aware rules
do not read the history directly; a policy file declares named facts (counts of
an action within a window, and whether an action has happened once in the run)
and the broker computes them before each decision and hands them to the engine
as context. The vocabulary follows Dogwood's temporal ideas so that policies
written this way can move to Dogwood later.

Only completed, successful actions count toward facts, so refused attempts and
upstream failures never consume a quota. History is keyed by run and persisted
next to the run's checkpoints, so limits hold across suspend and resume. Each
entry carries the broker request identifier, and rebuilding from storage keeps
one entry per identifier, so replay never counts an action twice.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from tactus.policy.matching import matcher_applies_to
from tactus.policy.policy_file import HistoryQueryDeclarations
from tactus.policy.vocabulary import PolicyActionKind, PolicyResource, PolicyResourceType

ACTION_OUTCOME_SUCCEEDED = "succeeded"
ACTION_OUTCOME_FAILED = "failed"
ACTION_OUTCOME_DENIED = "denied"
HISTORY_FILE_FORMAT_VERSION = 1


@dataclass(frozen=True)
class PolicyActionHistoryEntry:
    broker_request_identifier: str
    action_name: str
    resource_type_name: str
    resource_attributes: Mapping[str, str]
    outcome: str
    completed_at_epoch_seconds: float

    def resource(self) -> PolicyResource:
        return PolicyResource(PolicyResourceType(self.resource_type_name), self.resource_attributes)

    def to_serializable(self) -> dict[str, Any]:
        serializable_entry = asdict(self)
        serializable_entry["resource_attributes"] = dict(self.resource_attributes)
        return serializable_entry

    @classmethod
    def from_serializable(cls, serialized_entry: Mapping[str, Any]) -> PolicyActionHistoryEntry:
        return cls(
            broker_request_identifier=str(serialized_entry["broker_request_identifier"]),
            action_name=str(serialized_entry["action_name"]),
            resource_type_name=str(serialized_entry["resource_type_name"]),
            resource_attributes=dict(serialized_entry.get("resource_attributes") or {}),
            outcome=str(serialized_entry["outcome"]),
            completed_at_epoch_seconds=float(serialized_entry["completed_at_epoch_seconds"]),
        )


class PolicyActionHistory:
    def __init__(
        self,
        entries: Iterable[PolicyActionHistoryEntry] = (),
        *,
        clock: Callable[[], float] = time.time,
    ):
        self._clock = clock
        self._entries_by_broker_request_identifier: dict[str, PolicyActionHistoryEntry] = {}
        for entry in entries:
            self._entries_by_broker_request_identifier.setdefault(
                entry.broker_request_identifier, entry
            )

    @property
    def entries(self) -> list[PolicyActionHistoryEntry]:
        return list(self._entries_by_broker_request_identifier.values())

    def current_epoch_seconds(self) -> float:
        return self._clock()

    def record_action_outcome(
        self,
        *,
        broker_request_identifier: str,
        action_kind: PolicyActionKind,
        resource: PolicyResource,
        outcome: str,
    ) -> bool:
        if broker_request_identifier in self._entries_by_broker_request_identifier:
            return False
        self._entries_by_broker_request_identifier[broker_request_identifier] = (
            PolicyActionHistoryEntry(
                broker_request_identifier=broker_request_identifier,
                action_name=action_kind.value,
                resource_type_name=resource.resource_type.value,
                resource_attributes=dict(resource.attributes),
                outcome=outcome,
                completed_at_epoch_seconds=self._clock(),
            )
        )
        return True

    def _succeeded_entries_matching(self, matcher) -> Iterable[PolicyActionHistoryEntry]:
        for entry in self._entries_by_broker_request_identifier.values():
            if entry.outcome != ACTION_OUTCOME_SUCCEEDED:
                continue
            if matcher_applies_to(matcher, PolicyActionKind(entry.action_name), entry.resource()):
                yield entry

    def compute_history_facts(self, declarations: HistoryQueryDeclarations) -> dict[str, Any]:
        if declarations is None or declarations.is_empty:
            return {}
        now_epoch_seconds = self._clock()
        history_facts: dict[str, Any] = {}
        for count_declaration in declarations.counts:
            earliest_counted_epoch_seconds = (
                now_epoch_seconds - count_declaration.window_seconds
                if count_declaration.window_seconds is not None
                else float("-inf")
            )
            history_facts[count_declaration.fact_name] = sum(
                1
                for entry in self._succeeded_entries_matching(count_declaration.matcher)
                if entry.completed_at_epoch_seconds > earliest_counted_epoch_seconds
            )
        for once_declaration in declarations.once:
            history_facts[once_declaration.fact_name] = any(
                True for _ in self._succeeded_entries_matching(once_declaration.matcher)
            )
        return history_facts

    def to_serializable(self) -> dict[str, Any]:
        return {
            "version": HISTORY_FILE_FORMAT_VERSION,
            "entries": [entry.to_serializable() for entry in self.entries],
        }

    @classmethod
    def from_serializable(
        cls, serialized_history: Mapping[str, Any], *, clock: Callable[[], float] = time.time
    ) -> PolicyActionHistory:
        return cls(
            (
                PolicyActionHistoryEntry.from_serializable(serialized_entry)
                for serialized_entry in serialized_history.get("entries") or []
            ),
            clock=clock,
        )


_UNSAFE_FILE_NAME_CHARACTERS = re.compile(r"[^A-Za-z0-9._-]+")


class FilePolicyHistoryStore:
    def __init__(self, history_directory: str | Path):
        self._history_directory = Path(history_directory).expanduser()

    def history_file_path(self, run_identifier: str) -> Path:
        safe_run_identifier = _UNSAFE_FILE_NAME_CHARACTERS.sub("_", run_identifier) or "run"
        return self._history_directory / f"{safe_run_identifier}.policy-history.json"

    def load(
        self, run_identifier: str, *, clock: Callable[[], float] = time.time
    ) -> PolicyActionHistory:
        history_file_path = self.history_file_path(run_identifier)
        if not history_file_path.exists():
            return PolicyActionHistory(clock=clock)
        serialized_history = json.loads(history_file_path.read_text(encoding="utf-8"))
        return PolicyActionHistory.from_serializable(serialized_history, clock=clock)

    def save(self, run_identifier: str, history: PolicyActionHistory) -> None:
        history_file_path = self.history_file_path(run_identifier)
        history_file_path.parent.mkdir(parents=True, exist_ok=True)
        file_descriptor, temporary_path = tempfile.mkstemp(
            dir=str(history_file_path.parent), suffix=".tmp"
        )
        with os.fdopen(file_descriptor, "w", encoding="utf-8") as temporary_file:
            json.dump(history.to_serializable(), temporary_file)
        os.replace(temporary_path, history_file_path)


class NoPersistencePolicyHistoryStore:
    def load(
        self, run_identifier: str, *, clock: Callable[[], float] = time.time
    ) -> PolicyActionHistory:
        return PolicyActionHistory(clock=clock)

    def save(self, run_identifier: str, history: PolicyActionHistory) -> None:
        return None


def build_policy_history_store(history_directory: Optional[str | Path]):
    if history_directory is None:
        return NoPersistencePolicyHistoryStore()
    return FilePolicyHistoryStore(history_directory)
