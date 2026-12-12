"""Runs a Tactus procedure for each AgentCore Runtime invocation.

One AgentCore runtime session is one procedure run. Every invocation returns an outcome
document with a status:

- COMPLETED with the procedure's result
- FAILED with an error
- WAITING_FOR_HUMAN with the pending request
- WAITING_FOR_TIME with the time the run is due to resume
- WAITING_FOR_CHILDREN with the children that are still pending

A host that stores procedures as data gives the handler a procedure source resolver instead
of a packaged file: it is called for every invocation with the payload and the session id and
returns the ProcedureSource to run. The run then belongs to the session id alone, so one
session can run successive versions of a procedure. A waiting run resumes only on the source
it started on, unless the payload carries "accept_changed_procedure_version": true.

A waiting run is continued by invoking the same runtimeSessionId again. The invocation
payload then holds a "resume" list of events: human_response, child_result, or nothing
for a plain replay (a timer that came due). Checkpoints that already exist are replayed
and the procedure continues from the first one that does not.
"""

import asyncio
import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from tactus.adapters.agentcore.child_waits import (
    AgentCoreChildResolver,
    ChildStarter,
    ParentNotifier,
)
from tactus.adapters.agentcore.host_records import (
    CHILD_RESULT_RECORD_TYPE,
    INVOCATION_INPUT_RECORD_TYPE,
    HUMAN_RESPONSE_RECORD_TYPE,
    PARENT_LINK_RECORD_TYPE,
    HostRecordLog,
    host_record_log_for,
)
from tactus.adapters.agentcore.human_handler import (
    AgentCoreHumanHandler,
    HumanRequestNotifier,
)
from tactus.adapters.agentcore.procedure_mode import reactive_procedure_refusal
from tactus.adapters.agentcore.resume_scheduler import ResumeScheduler
from tactus.adapters.memory import MemoryStorage
from tactus.core.runtime import TactusRuntime
from tactus.session.short_run_host import (
    WAITING_STATUS_PREFIX,
    ProcedureSource,
    record_source_of_paused_run,
    refusal_to_resume_on_changed_source,
)

logger = logging.getLogger(__name__)

INVOCATION_INPUT_KEY = "input"
RESUME_KEY = "resume"
PARENT_KEY = "parent"
ACCEPT_CHANGED_PROCEDURE_VERSION_KEY = "accept_changed_procedure_version"
SESSION_RUN_NAME = "session"

ProcedureSourceResolver = Callable[[Dict[str, Any], str], ProcedureSource]


class InvocationHandlerConfigurationError(ValueError):
    pass


MINIMUM_SCHEDULE_DELAY = timedelta(seconds=75)

STATUS_RUNNING = "RUNNING"
STATUS_COMPLETED = "COMPLETED"
STATUS_FAILED = "FAILED"
STATUS_WAITING_FOR_HUMAN = "WAITING_FOR_HUMAN"
STATUS_WAITING_FOR_TIME = "WAITING_FOR_TIME"
STATUS_WAITING_FOR_CHILDREN = "WAITING_FOR_CHILDREN"


def procedure_identifier_for_session(procedure_name: str, runtime_session_id: str) -> str:
    return f"{procedure_name}-{runtime_session_id}"


def build_storage_backend(
    memory_id: Optional[str],
    region_name: Optional[str],
    tenant_scope: Optional[str] = None,
    require_tenant_scope: bool = False,
) -> Any:
    if memory_id is None:
        return MemoryStorage()
    from tactus.adapters.agentcore.memory_storage import AgentCoreMemoryStorage

    return AgentCoreMemoryStorage(
        memory_id,
        region_name=region_name,
        tenant_scope=tenant_scope,
        require_tenant_scope=require_tenant_scope,
    )


def tenant_scope_from_session_identifier(runtime_session_id: str, delimiter: str) -> Optional[str]:
    """The part of a runtime session id before the operator's delimiter, if it has one."""
    scope, found_delimiter, remainder = runtime_session_id.partition(delimiter)
    if not found_delimiter or not scope or not remainder:
        return None
    return scope


def record_resume_events(
    procedure_identifier: str, host_records: HostRecordLog, resume_events: List[Dict[str, Any]]
) -> None:
    now_text = datetime.now(timezone.utc).isoformat()
    for event in resume_events:
        kind = event.get("kind")
        if kind == "human_response":
            host_records.append_record(
                procedure_identifier,
                HUMAN_RESPONSE_RECORD_TYPE,
                {
                    "request_id": event["request_id"],
                    "value": event.get("value"),
                    "responded_at": now_text,
                },
            )
        elif kind == "child_result":
            result_record = {
                key: event[key] for key in ("id", "status", "result", "error") if key in event
            }
            host_records.append_record(
                procedure_identifier, CHILD_RESULT_RECORD_TYPE, result_record
            )
        else:
            raise ValueError(f"unknown resume event kind {kind!r}")


class ProcedureInvocationHandler:
    def __init__(
        self,
        procedure_path: Optional[Path] = None,
        *,
        procedure_source_resolver: Optional[ProcedureSourceResolver] = None,
        memory_id: Optional[str] = None,
        region_name: Optional[str] = None,
        runtime_options: Optional[Dict[str, Any]] = None,
        resume_scheduler: Optional[ResumeScheduler] = None,
        child_starter: Optional[ChildStarter] = None,
        parent_notifier: Optional[ParentNotifier] = None,
        human_request_notifiers: Optional[List[HumanRequestNotifier]] = None,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        clock_input_name: Optional[str] = None,
        tenant_scope: Optional[str] = None,
        tenant_scope_session_delimiter: Optional[str] = None,
        require_tenant_scope: bool = False,
    ):
        if (procedure_path is None) == (procedure_source_resolver is None):
            raise InvocationHandlerConfigurationError(
                "Give the handler either a packaged procedure path or a procedure source "
                "resolver, not both and not neither."
            )
        self._tenant_scope = tenant_scope
        self._tenant_scope_session_delimiter = tenant_scope_session_delimiter
        self._require_tenant_scope = require_tenant_scope
        self._procedure_path = procedure_path
        self._procedure_source_resolver = procedure_source_resolver
        self._source = procedure_path.read_text() if procedure_path is not None else None
        self._procedure_name = procedure_path.stem if procedure_path is not None else None
        self._refusal = (
            reactive_procedure_refusal(self._source, procedure_path.name)
            if procedure_path is not None
            else None
        )
        self._refusal_by_source_hash: Dict[str, Optional[str]] = {}
        self._memory_id = memory_id
        self._region_name = region_name
        self._runtime_options = runtime_options or {}
        self._resume_scheduler = resume_scheduler
        self._child_starter = child_starter
        self._parent_notifier = parent_notifier
        self._human_request_notifiers = human_request_notifiers or []
        self._clock = clock
        self._clock_input_name = clock_input_name
        self._storage_backend_by_session: Dict[str, Any] = {}
        self._host_records_by_session: Dict[str, HostRecordLog] = {}
        self._lock_by_session: Dict[str, threading.Lock] = {}

    def _storage_for(self, runtime_session_id: str) -> Any:
        if runtime_session_id not in self._storage_backend_by_session:
            scope = self._tenant_scope
            if scope is None and self._tenant_scope_session_delimiter:
                scope = tenant_scope_from_session_identifier(
                    runtime_session_id, self._tenant_scope_session_delimiter
                )
                if scope is None and self._memory_id is not None:
                    raise ValueError(
                        "the runtime session id does not start with a tenant scope and the "
                        "configured delimiter"
                    )
            self._storage_backend_by_session[runtime_session_id] = build_storage_backend(
                self._memory_id, self._region_name, scope, self._require_tenant_scope
            )
        return self._storage_backend_by_session[runtime_session_id]

    async def invoke_async(
        self, payload: Dict[str, Any], runtime_session_id: str
    ) -> Dict[str, Any]:
        session_lock = self._lock_by_session.setdefault(runtime_session_id, threading.Lock())
        await asyncio.to_thread(session_lock.acquire)
        try:
            outcome = await self._invoke_one_at_a_time(payload, runtime_session_id)
        finally:
            session_lock.release()
        return outcome

    def invoke(self, payload: Dict[str, Any], runtime_session_id: str) -> Dict[str, Any]:
        return asyncio.run(self.invoke_async(payload, runtime_session_id))

    __call__ = invoke

    async def _invoke_one_at_a_time(
        self, payload: Dict[str, Any], runtime_session_id: str
    ) -> Dict[str, Any]:
        if self._refusal is not None:
            return {"status": STATUS_FAILED, "error": self._refusal}
        procedure_source = self._resolved_procedure_source(payload, runtime_session_id)
        if procedure_source is not None:
            resolved_source_refusal = self._refusal_for_resolved_source(procedure_source)
            if resolved_source_refusal is not None:
                return {"status": STATUS_FAILED, "error": resolved_source_refusal}
        procedure_identifier = procedure_identifier_for_session(
            self._procedure_name or SESSION_RUN_NAME, runtime_session_id
        )
        storage_backend = self._storage_for(runtime_session_id)
        if procedure_source is not None and not payload.get(ACCEPT_CHANGED_PROCEDURE_VERSION_KEY):
            changed_source_refusal = refusal_to_resume_on_changed_source(
                storage_backend, procedure_identifier, procedure_source
            )
            if changed_source_refusal is not None:
                return {"status": STATUS_FAILED, "error": changed_source_refusal}
        if runtime_session_id not in self._host_records_by_session:
            self._host_records_by_session[runtime_session_id] = host_record_log_for(storage_backend)
        host_records = self._host_records_by_session[runtime_session_id]
        parent_links = self._remember_parent(procedure_identifier, host_records, payload)
        procedure_input = self._invocation_input(procedure_identifier, host_records, payload)
        record_resume_events(procedure_identifier, host_records, payload.get(RESUME_KEY, []))

        runtime_options = dict(self._runtime_options)
        runtime_options["hitl_handler"] = AgentCoreHumanHandler(
            host_records, notifiers=self._human_request_notifiers, clock=self._clock
        )
        if self._child_starter is not None:
            runtime_options["child_wait_resolver"] = AgentCoreChildResolver(
                procedure_identifier,
                runtime_session_id,
                host_records,
                self._child_starter,
                depth=parent_links[0].get("depth", 1) if parent_links else 0,
            )
        runtime = TactusRuntime(
            procedure_id=procedure_identifier,
            storage_backend=storage_backend,
            source_file_path=(
                str(self._procedure_path.resolve()) if self._procedure_path is not None else None
            ),
            **runtime_options,
        )
        self._record_run_started(storage_backend, procedure_identifier)
        try:
            execution_result = await runtime.execute(
                source=(
                    procedure_source.source_text if procedure_source is not None else self._source
                ),
                context=dict(procedure_input),
                format="lua",
            )
        except Exception:
            self._record_outcome_status(
                storage_backend, procedure_identifier, {"status": STATUS_FAILED}
            )
            raise
        outcome = self._outcome_from(execution_result, procedure_identifier, host_records)
        self._record_outcome_status(storage_backend, procedure_identifier, outcome)
        if procedure_source is not None:
            record_source_of_paused_run(
                storage_backend,
                procedure_identifier,
                procedure_source,
                paused=outcome["status"].startswith(WAITING_STATUS_PREFIX),
            )
        if outcome["status"] in (STATUS_COMPLETED, STATUS_FAILED):
            self._notify_parent_if_any(procedure_identifier, host_records, outcome)
        self._schedule_resume_if_needed(runtime_session_id, outcome)
        return outcome

    def recorded_status(self, runtime_session_id: str) -> Dict[str, Any]:
        """What storage says about the session's run, without running anything.

        A run that the service ended before it could record an outcome still reads RUNNING
        here, with the number of steps it saved: invoking the session again resumes it from
        those steps.
        """
        if self._procedure_name is None and self._procedure_source_resolver is None:
            return {"status": STATUS_FAILED, "error": "this handler has no procedure"}
        procedure_identifier = procedure_identifier_for_session(
            self._procedure_name or SESSION_RUN_NAME, runtime_session_id
        )
        run_metadata = self._storage_for(runtime_session_id).load_procedure_metadata(
            procedure_identifier
        )
        return {
            "status": run_metadata.status,
            "saved_steps": len(run_metadata.execution_log),
        }

    def _resolved_procedure_source(
        self, payload: Dict[str, Any], runtime_session_id: str
    ) -> Optional[ProcedureSource]:
        if self._procedure_source_resolver is None:
            return None
        return self._procedure_source_resolver(payload, runtime_session_id)

    def _refusal_for_resolved_source(self, procedure_source: ProcedureSource) -> Optional[str]:
        source_hash = procedure_source.source_hash
        if source_hash not in self._refusal_by_source_hash:
            self._refusal_by_source_hash[source_hash] = reactive_procedure_refusal(
                procedure_source.source_text,
                f"{procedure_source.procedure_id} version {procedure_source.version_label}",
            )
        return self._refusal_by_source_hash[source_hash]

    def _record_run_started(self, storage_backend: Any, procedure_identifier: str) -> None:
        if self._runtime_options.get("short_run_session"):
            return
        try:
            storage_backend.update_procedure_status(procedure_identifier, STATUS_RUNNING)
        except Exception:
            logger.exception("could not record that the run started")

    def _record_outcome_status(
        self, storage_backend: Any, procedure_identifier: str, outcome: Dict[str, Any]
    ) -> None:
        waiting_on_message_id = None
        if outcome["status"] == STATUS_WAITING_FOR_HUMAN:
            waiting_on_message_id = outcome["request"].get("request_id")
        try:
            storage_backend.update_procedure_status(
                procedure_identifier, outcome["status"], waiting_on_message_id
            )
        except Exception:
            if outcome["status"] in (STATUS_COMPLETED, STATUS_FAILED):
                raise
            logger.exception("could not record the status of a waiting run")

    def _remember_parent(
        self, procedure_identifier: str, host_records: HostRecordLog, payload: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        parent = payload.get(PARENT_KEY)
        links = host_records.load_records(procedure_identifier, PARENT_LINK_RECORD_TYPE)
        if parent and not links:
            host_records.append_record(procedure_identifier, PARENT_LINK_RECORD_TYPE, parent)
            links = [parent]
        return links

    def _invocation_input(
        self, procedure_identifier: str, host_records: HostRecordLog, payload: Dict[str, Any]
    ) -> Dict[str, Any]:
        if INVOCATION_INPUT_KEY in payload:
            procedure_input = dict(payload[INVOCATION_INPUT_KEY])
            if self._clock_input_name and self._clock_input_name not in procedure_input:
                procedure_input[self._clock_input_name] = int(self._clock().timestamp())
            host_records.append_record(
                procedure_identifier, INVOCATION_INPUT_RECORD_TYPE, {"input": procedure_input}
            )
            return procedure_input
        stored = host_records.load_records(procedure_identifier, INVOCATION_INPUT_RECORD_TYPE)
        return stored[-1]["input"] if stored else {}

    def _notify_parent_if_any(
        self, procedure_identifier: str, host_records: HostRecordLog, outcome: Dict[str, Any]
    ) -> None:
        links = host_records.load_records(procedure_identifier, PARENT_LINK_RECORD_TYPE)
        if links and self._parent_notifier is not None:
            self._parent_notifier.notify_parent(links[0], outcome)

    def _outcome_from(
        self, execution_result: Dict[str, Any], procedure_identifier: str, host_records
    ) -> Dict[str, Any]:
        status = execution_result.get("status")
        if execution_result.get("success"):
            return {"status": STATUS_COMPLETED, "result": execution_result.get("result")}
        if status == STATUS_WAITING_FOR_HUMAN:
            request_id = execution_result.get("pending_message_id")
            pending = AgentCoreHumanHandler(host_records).pending_request(
                procedure_identifier, request_id
            )
            return {"status": status, "request": pending or {"request_id": request_id}}
        if status == STATUS_WAITING_FOR_TIME:
            return {
                "status": status,
                "resume_at": execution_result["resume_at"],
                "continuation_key": execution_result["continuation_key"],
                "reason": execution_result["reason"],
            }
        if status == STATUS_WAITING_FOR_CHILDREN:
            return {"status": status, "children": execution_result["children"]}
        failure_description = execution_result.get("error") or status or "unknown failure"
        return {"status": STATUS_FAILED, "error": str(failure_description)}

    def _schedule_resume_if_needed(self, runtime_session_id: str, outcome: Dict[str, Any]) -> None:
        if self._resume_scheduler is None:
            return
        due_text = None
        if outcome["status"] == STATUS_WAITING_FOR_TIME:
            due_text = outcome["resume_at"]
        elif outcome["status"] == STATUS_WAITING_FOR_HUMAN:
            due_text = outcome["request"].get("expires_at")
        if not due_text:
            return
        due = datetime.fromisoformat(due_text.replace("Z", "+00:00"))
        self._resume_scheduler.schedule_resume(
            runtime_session_id, max(due, self._clock() + MINIMUM_SCHEDULE_DELAY)
        )


def create_invocation_handler(
    procedure_path: Optional[Path] = None, **options: Any
) -> ProcedureInvocationHandler:
    return ProcedureInvocationHandler(procedure_path, **options)
