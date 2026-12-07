"""Building the policy decision point for one sandboxed run from sandbox configuration."""

from __future__ import annotations

from collections.abc import Set
from pathlib import Path
from typing import Any, Callable, Optional

from tactus.policy.decision_point import PolicyDecisionPoint
from tactus.policy.engine_registry import build_policy_engine
from tactus.policy.history import build_policy_history_store
from tactus.policy.policy_file import PolicyFileDocument, load_policy_document_from_path

DEFAULT_POLICY_HISTORY_DIRECTORY = "~/.tactus/policy-history"


def load_policy_document_or_default(policy_file_path: Optional[str]) -> PolicyFileDocument:
    if not policy_file_path:
        return PolicyFileDocument()
    return load_policy_document_from_path(policy_file_path)


def build_sandbox_policy_decision_point(
    *,
    policy_file_path: Optional[str],
    policy_history_directory: Optional[str] = DEFAULT_POLICY_HISTORY_DIRECTORY,
    registered_host_tool_names: Optional[Set[str]] = None,
    event_handler: Optional[Callable[[dict[str, Any]], None]] = None,
    run_identifier: str = "",
    procedure_identifier: str = "",
) -> PolicyDecisionPoint:
    policy_document = load_policy_document_or_default(policy_file_path)
    policy_engine = build_policy_engine(
        policy_document, registered_host_tool_names=registered_host_tool_names
    )
    return PolicyDecisionPoint(
        policy_engine,
        event_handler=event_handler,
        run_identifier=run_identifier,
        procedure_identifier=procedure_identifier,
        history_store=build_policy_history_store(policy_history_directory),
    )


def procedure_identifier_from_source(
    source_file_path: Optional[str], task_name: Optional[str] = None
) -> str:
    if source_file_path:
        return Path(source_file_path).stem
    return task_name or ""
