"""Runs a Tactus procedure for each AgentCore Runtime invocation.

One AgentCore runtime session is one procedure run. Invoking again with the same
runtimeSessionId resumes the same run: checkpoints that already exist are replayed and the
procedure continues from the first one that does not. With an AgentCore Memory resource
configured the checkpoints and policy history also survive the session's microVM.
"""

import asyncio
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from tactus.adapters.memory import MemoryStorage
from tactus.core.runtime import TactusRuntime

INVOCATION_INPUT_KEY = "input"


class ProcedureInvocationFailedError(RuntimeError):
    pass


def procedure_identifier_for_session(procedure_name: str, runtime_session_id: str) -> str:
    return f"{procedure_name}-{runtime_session_id}"


def build_storage_backend(memory_id: Optional[str], region_name: Optional[str]) -> Any:
    if memory_id is None:
        return MemoryStorage()
    from tactus.adapters.agentcore.memory_storage import AgentCoreMemoryStorage

    return AgentCoreMemoryStorage(memory_id, region_name=region_name)


def create_invocation_handler(
    procedure_path: Path,
    *,
    memory_id: Optional[str] = None,
    region_name: Optional[str] = None,
    runtime_options: Optional[Dict[str, Any]] = None,
) -> Callable[[Dict[str, Any], str], Any]:
    source = procedure_path.read_text()
    procedure_name = procedure_path.stem
    storage_backend_by_session: Dict[str, Any] = {}
    lock_by_session: Dict[str, asyncio.Lock] = {}

    async def invoke(payload: Dict[str, Any], runtime_session_id: str) -> Any:
        session_lock = lock_by_session.setdefault(runtime_session_id, asyncio.Lock())
        async with session_lock:
            return await invoke_one_at_a_time(payload, runtime_session_id)

    async def invoke_one_at_a_time(payload: Dict[str, Any], runtime_session_id: str) -> Any:
        storage_backend = storage_backend_by_session.get(runtime_session_id)
        if storage_backend is None:
            storage_backend = build_storage_backend(memory_id, region_name)
            storage_backend_by_session[runtime_session_id] = storage_backend
        runtime = TactusRuntime(
            procedure_id=procedure_identifier_for_session(procedure_name, runtime_session_id),
            storage_backend=storage_backend,
            source_file_path=str(procedure_path.resolve()),
            **(runtime_options or {}),
        )
        procedure_input = payload.get(INVOCATION_INPUT_KEY, payload)
        execution_result = await runtime.execute(
            source=source, context=dict(procedure_input), format="lua"
        )
        procedure_identifier = procedure_identifier_for_session(procedure_name, runtime_session_id)
        if not execution_result.get("success"):
            storage_backend.update_procedure_status(procedure_identifier, "FAILED")
            failure_description = execution_result.get("error") or execution_result.get("status")
            raise ProcedureInvocationFailedError(
                f"Procedure '{procedure_name}' did not complete: {failure_description}"
            )
        storage_backend.update_procedure_status(procedure_identifier, "COMPLETED")
        return execution_result.get("result")

    def invoke_blocking(payload: Dict[str, Any], runtime_session_id: str) -> Any:
        return asyncio.run(invoke(payload, runtime_session_id))

    invoke_blocking.invoke_async = invoke
    return invoke_blocking
