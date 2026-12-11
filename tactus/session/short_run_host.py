"""Runs one procedure as a series of short runs that share a session."""

import asyncio
import contextlib
import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ContextManager, Dict, Mapping, Optional

from tactus.core.runtime import TactusRuntime

STATUS_COMPLETED = "COMPLETED"
STATUS_FAILED = "FAILED"
WAITING_STATUS_PREFIX = "WAITING"


class ShortRunHostConfigurationError(ValueError):
    pass


@dataclass(frozen=True)
class ProcedureSource:
    """Procedure source that the host loaded itself, with the name and version it knows it by."""

    procedure_id: str
    version_label: str
    source_text: str

    @property
    def source_hash(self) -> str:
        return hashlib.sha256(self.source_text.encode("utf-8")).hexdigest()

    def to_record(self) -> Dict[str, str]:
        return {
            "procedure_id": self.procedure_id,
            "version_label": self.version_label,
            "source_hash": self.source_hash,
        }


def describe_recorded_source(recorded_source: Mapping[str, str]) -> str:
    return (
        f"{recorded_source.get('procedure_id', 'unknown procedure')} "
        f"version {recorded_source.get('version_label', 'unknown')} "
        f"(source hash {str(recorded_source.get('source_hash', 'unknown'))[:12]})"
    )


def refusal_to_resume_on_changed_source(
    storage_backend: Any,
    run_identifier: str,
    procedure_source: Optional[ProcedureSource],
) -> Optional[str]:
    """Why the paused run cannot resume on the source given now, or None when it can."""
    run_metadata = storage_backend.load_procedure_metadata(run_identifier)
    recorded_source = dict(run_metadata.paused_procedure_source or {})
    if not run_metadata.status.startswith(WAITING_STATUS_PREFIX) or not recorded_source:
        return None
    if procedure_source is None:
        return (
            f"Run {run_identifier} is paused on {describe_recorded_source(recorded_source)}, "
            "and this call gave no procedure source. Pass that version to resume it, or accept "
            "the changed procedure version to resume it on the packaged procedure file."
        )
    if procedure_source.to_record() == recorded_source:
        return None
    return (
        f"Run {run_identifier} is paused on {describe_recorded_source(recorded_source)}, "
        f"and this call gave {describe_recorded_source(procedure_source.to_record())}. "
        "A paused run resumes only on the source it started on. Pass the first version to "
        "resume it, or accept the changed procedure version to resume it on the new one."
    )


def record_source_of_paused_run(
    storage_backend: Any,
    run_identifier: str,
    procedure_source: Optional[ProcedureSource],
    paused: bool,
) -> None:
    """Keep the source a paused run started on with the run, and forget it once the run ends."""
    run_metadata = storage_backend.load_procedure_metadata(run_identifier)
    source_to_record = (
        procedure_source.to_record() if paused and procedure_source is not None else {}
    )
    if dict(run_metadata.paused_procedure_source or {}) == source_to_record:
        return
    run_metadata.paused_procedure_source = source_to_record
    storage_backend.save_procedure_metadata(run_identifier, run_metadata)


@dataclass
class ShortRunOutcome:
    """What one short run produced: the procedure's output, or the error that ended it."""

    session_id: str
    status: str
    result: Any = None
    error: Optional[str] = None
    waiting_status: Optional[str] = None

    @property
    def completed(self) -> bool:
        return self.status == STATUS_COMPLETED

    def to_document(self) -> Dict[str, Any]:
        document: Dict[str, Any] = {"session_id": self.session_id, "status": self.status}
        if self.completed:
            document["result"] = self.result
        if self.error:
            document["error"] = self.error
        if self.waiting_status:
            document["waiting_status"] = self.waiting_status
        return document


class ShortRunHost:
    """Handles one event per call, using the storage and the lock you give it.

    The storage keeps each session's State, saved conversation history, policy history and
    any paused run. The lock makes a session handle one event at a time. Between the two, a
    series of calls with the same session id behaves like one agent that stayed running.

    Give the procedure as a file path here, or as a ProcedureSource on each call when the host
    stores procedures as data and loads the published version at run time. State, conversation
    history and policy history belong to the session id, so one session can run successive
    versions of a procedure. A paused run is the exception: it resumes only on the source it
    started on, unless the call accepts the change.
    """

    def __init__(
        self,
        procedure_path: Optional[Path],
        storage_backend: Any,
        session_lock: Optional[Any] = None,
        runtime_options: Optional[Dict[str, Any]] = None,
        saved_history_message_limit: int = 100,
        mock_all_agents: bool = False,
    ):
        self._procedure_path = Path(procedure_path) if procedure_path is not None else None
        self._source = self._procedure_path.read_text() if self._procedure_path else None
        self._storage_backend = storage_backend
        self._session_lock = session_lock
        self._runtime_options = dict(runtime_options or {})
        self._saved_history_message_limit = saved_history_message_limit
        self._mock_all_agents = mock_all_agents

    def _lock_for(self, session_id: str) -> ContextManager[Any]:
        if self._session_lock is None:
            return contextlib.nullcontext()
        return self._session_lock.hold(session_id)

    def _source_text_and_location(
        self, procedure_source: Optional[ProcedureSource]
    ) -> tuple[str, Optional[str]]:
        if procedure_source is not None:
            return procedure_source.source_text, None
        if self._procedure_path is None or self._source is None:
            raise ShortRunHostConfigurationError(
                "This host was created without a procedure path, so every call must pass "
                "procedure_source."
            )
        return self._source, str(self._procedure_path.resolve())

    async def handle_async(
        self,
        session_id: str,
        procedure_input: Mapping[str, Any],
        procedure_source: Optional[ProcedureSource] = None,
        accept_changed_procedure_version: bool = False,
    ) -> ShortRunOutcome:
        source_text, source_file_path = self._source_text_and_location(procedure_source)
        with self._lock_for(session_id):
            if not accept_changed_procedure_version:
                refusal = refusal_to_resume_on_changed_source(
                    self._storage_backend, session_id, procedure_source
                )
                if refusal:
                    return ShortRunOutcome(
                        session_id=session_id, status=STATUS_FAILED, error=refusal
                    )
            runtime = TactusRuntime(
                procedure_id=session_id,
                storage_backend=self._storage_backend,
                source_file_path=source_file_path,
                short_run_session=True,
                saved_history_message_limit=self._saved_history_message_limit,
                **self._runtime_options,
            )
            if self._mock_all_agents:
                from tactus.core.mocking import MockManager, set_current_mock_manager

                mock_manager = MockManager()
                mock_manager.enable_mock()
                runtime.mock_manager = mock_manager
                runtime.mock_all_agents = True
                set_current_mock_manager(mock_manager)
            execution_result = await runtime.execute(
                source=source_text, context=dict(procedure_input), format="lua"
            )
            paused = str(execution_result.get("status") or "").startswith(WAITING_STATUS_PREFIX)
            record_source_of_paused_run(self._storage_backend, session_id, procedure_source, paused)
        if execution_result.get("success"):
            return ShortRunOutcome(
                session_id=session_id,
                status=STATUS_COMPLETED,
                result=execution_result.get("result"),
            )
        waiting_status = execution_result.get("status")
        return ShortRunOutcome(
            session_id=session_id,
            status=waiting_status or STATUS_FAILED,
            error=execution_result.get("error") or execution_result.get("message"),
            waiting_status=waiting_status,
        )

    def handle(
        self,
        session_id: str,
        procedure_input: Mapping[str, Any],
        procedure_source: Optional[ProcedureSource] = None,
        accept_changed_procedure_version: bool = False,
    ) -> ShortRunOutcome:
        return asyncio.run(
            self.handle_async(
                session_id,
                procedure_input,
                procedure_source=procedure_source,
                accept_changed_procedure_version=accept_changed_procedure_version,
            )
        )
