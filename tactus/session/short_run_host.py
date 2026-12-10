"""Runs one procedure as a series of short runs that share a session."""

import asyncio
import contextlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, ContextManager, Dict, Mapping, Optional

from tactus.core.runtime import TactusRuntime

STATUS_COMPLETED = "COMPLETED"
STATUS_FAILED = "FAILED"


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
    """

    def __init__(
        self,
        procedure_path: Path,
        storage_backend: Any,
        session_lock: Optional[Any] = None,
        runtime_options: Optional[Dict[str, Any]] = None,
        saved_history_message_limit: int = 100,
        mock_all_agents: bool = False,
    ):
        self._procedure_path = Path(procedure_path)
        self._source = self._procedure_path.read_text()
        self._storage_backend = storage_backend
        self._session_lock = session_lock
        self._runtime_options = dict(runtime_options or {})
        self._saved_history_message_limit = saved_history_message_limit
        self._mock_all_agents = mock_all_agents

    def _lock_for(self, session_id: str) -> ContextManager[Any]:
        if self._session_lock is None:
            return contextlib.nullcontext()
        return self._session_lock.hold(session_id)

    async def handle_async(
        self, session_id: str, procedure_input: Mapping[str, Any]
    ) -> ShortRunOutcome:
        with self._lock_for(session_id):
            runtime = TactusRuntime(
                procedure_id=session_id,
                storage_backend=self._storage_backend,
                source_file_path=str(self._procedure_path.resolve()),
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
                source=self._source, context=dict(procedure_input), format="lua"
            )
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

    def handle(self, session_id: str, procedure_input: Mapping[str, Any]) -> ShortRunOutcome:
        return asyncio.run(self.handle_async(session_id, procedure_input))
