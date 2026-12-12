"""
File-based storage backend for Tactus.

Stores procedure metadata and execution log as JSON files on disk.
"""

import json
import os
import threading
from pathlib import Path
from typing import Any, Callable, Optional
from datetime import datetime

from tactus.adapters.memory import _detach_lua_value
from tactus.adapters.storage_identifiers import (
    PRIVATE_DIRECTORY_MODE,
    open_private_file,
    resolve_path_inside_directory,
    validate_storage_identifier,
)
from tactus.adapters.tenant_scope import resolve_tenant_scope, tenant_scope_is_required
from tactus.core import state_integrity
from tactus.protocols.models import (
    ProcedureMetadata,
    CheckpointEntry,
    ExecutionRun,
    Breakpoint,
    SourceLocation,
)


class FileStorage:
    """
    File-based storage backend.

    Stores each procedure's metadata in a separate JSON file:
    {storage_dir}/{procedure_id}.json
    """

    def __init__(
        self,
        storage_dir: str = "~/.tactus/storage",
        accept_unverified_state: bool = False,
        tenant_scope: Optional[str] = None,
        require_tenant_scope: bool = False,
    ):
        """
        Initialize file storage.

        Args:
            storage_dir: Directory to store procedure files
            tenant_scope: Optional host-supplied tenant; files go under tenants/<scope>
            require_tenant_scope: Refuse to construct without a tenant scope
        """
        self.storage_dir = Path(storage_dir).expanduser()
        if tenant_scope or require_tenant_scope or tenant_scope_is_required():
            resolved_scope = resolve_tenant_scope(tenant_scope, "FileStorage", require_tenant_scope)
            if resolved_scope is not None:
                self.storage_dir = self.storage_dir / "tenants" / resolved_scope
        self._policy_event_file_lock = threading.Lock()
        self.accept_unverified_state = accept_unverified_state

        # Try to create directories, but don't fail if we can't
        # This allows read-only testing and defers errors to write operations
        try:
            self.storage_dir.mkdir(mode=PRIVATE_DIRECTORY_MODE, parents=True, exist_ok=True)
        except (PermissionError, OSError):
            pass  # Defer error to actual write operations

        # Create subdirectories for tracing
        self.traces_dir = self.storage_dir / "traces"
        self.runs_dir = self.traces_dir / "runs"
        self.breakpoints_dir = self.traces_dir / "breakpoints"
        self.index_file = self.traces_dir / "index.json"

        # Try to create subdirectories, but defer errors to write operations
        try:
            for private_directory in (self.traces_dir, self.runs_dir, self.breakpoints_dir):
                private_directory.mkdir(mode=PRIVATE_DIRECTORY_MODE, parents=True, exist_ok=True)
        except (PermissionError, OSError):
            pass  # Defer error to actual write operations

    def _get_file_path(self, procedure_id: str) -> Path:
        """Get the file path for a procedure."""
        return self._safe_path(self.storage_dir, procedure_id, ".json", "procedure id")

    def _safe_path(self, directory: Path, identifier: str, suffix: str, description: str) -> Path:
        validate_storage_identifier(identifier, description)
        return resolve_path_inside_directory(directory, f"{identifier}{suffix}")

    def _read_file(self, procedure_id: str) -> dict:
        """Read procedure file, return empty dict if not found."""
        file_path = self._get_file_path(procedure_id)
        if not file_path.exists():
            return {}

        try:
            with open(file_path, "r") as file_handle:
                stored_document = json.load(file_handle)
        except (json.JSONDecodeError, IOError) as error:
            raise RuntimeError(f"Failed to read procedure file {file_path}: {error}")
        if not isinstance(stored_document, dict):
            return stored_document
        return state_integrity.verify_state_document(
            stored_document,
            file_path.name,
            str(file_path),
            accept_unverified_state=self.accept_unverified_state,
        )

    def _write_file(self, procedure_id: str, data: dict) -> None:
        """Write procedure data to file."""
        file_path = self._get_file_path(procedure_id)

        signed_data = state_integrity.sign_state_document(data, file_path.name)
        try:
            with open_private_file(file_path, "w") as file_handle:
                json.dump(signed_data, file_handle, indent=2, default=str)
        except (IOError, OSError) as error:
            raise RuntimeError(f"Failed to write procedure file {file_path}: {error}")

    def _deserialize_result(self, result: Any) -> Any:
        """Deserialize checkpoint result, reconstructing Pydantic models."""
        if result is None:
            return None
        # Check if result is a serialized Pydantic model
        if isinstance(result, dict) and result.get("__pydantic__"):
            from tactus.protocols.models import HITLResponse

            model_name = result.get("__model__")
            # Remove metadata fields
            data = {k: v for k, v in result.items() if not k.startswith("__")}
            # Reconstruct based on model name
            if model_name == "HITLResponse":
                # Need to parse datetime string back to datetime
                if "responded_at" in data and isinstance(data["responded_at"], str):
                    data["responded_at"] = datetime.fromisoformat(data["responded_at"])
                return HITLResponse(**data)
            # Add other model types as needed
        return result

    def load_procedure_metadata(self, procedure_id: str) -> ProcedureMetadata:
        """Load procedure metadata from file."""
        data = self._read_file(procedure_id)

        if not data:
            # Create new metadata
            return ProcedureMetadata(procedure_id=procedure_id)

        # Convert stored execution log back to CheckpointEntry objects
        execution_log = []
        for entry_data in data.get("execution_log", []):
            # Rebuild SourceLocation if present
            source_location = None
            if entry_data.get("source_location"):
                source_location = SourceLocation(**entry_data["source_location"])

            execution_log.append(
                CheckpointEntry(
                    position=entry_data["position"],
                    type=entry_data["type"],
                    result=self._deserialize_result(entry_data["result"]),
                    timestamp=datetime.fromisoformat(entry_data["timestamp"]),
                    duration_ms=entry_data.get("duration_ms"),
                    input_hash=entry_data.get("input_hash"),
                    run_id=entry_data["run_id"],
                    source_location=source_location,
                    captured_vars=entry_data.get("captured_vars"),
                )
            )

        return ProcedureMetadata(
            procedure_id=procedure_id,
            execution_log=execution_log,
            replay_index=data.get("replay_index", 0),
            state=data.get("state", {}),
            lua_state=data.get("lua_state", {}),
            agent_histories=data.get("agent_histories", {}),
            status=data.get("status", "RUNNING"),
            waiting_on_message_id=data.get("waiting_on_message_id"),
            paused_procedure_source=dict(data.get("paused_procedure_source") or {}),
        )

    def _serialize_result(self, result: Any) -> Any:
        """Serialize checkpoint result, handling Pydantic models."""
        if result is None:
            return None
        # Check if result is a Pydantic model (has model_dump method)
        if hasattr(result, "model_dump"):
            return {
                "__pydantic__": True,
                "__model__": result.__class__.__name__,
                **result.model_dump(),
            }
        return result

    def save_procedure_metadata(self, procedure_id: str, metadata: ProcedureMetadata) -> None:
        """Save procedure metadata to file."""
        # Convert to serializable dict
        data = {
            "procedure_id": metadata.procedure_id,
            "execution_log": [
                {
                    "position": entry.position,
                    "type": entry.type,
                    "result": self._serialize_result(entry.result),
                    "timestamp": entry.timestamp.isoformat(),
                    "duration_ms": entry.duration_ms,
                    "input_hash": entry.input_hash,
                    "run_id": entry.run_id,
                    "source_location": (
                        entry.source_location.model_dump() if entry.source_location else None
                    ),
                    "captured_vars": entry.captured_vars,
                }
                for entry in metadata.execution_log
            ],
            "replay_index": metadata.replay_index,
            "state": metadata.state,
            "lua_state": metadata.lua_state,
            "agent_histories": metadata.agent_histories,
            "status": metadata.status,
            "waiting_on_message_id": metadata.waiting_on_message_id,
            "paused_procedure_source": dict(metadata.paused_procedure_source),
        }

        self._write_file(procedure_id, data)

    def update_procedure_status(
        self, procedure_id: str, status: str, waiting_on_message_id: Optional[str] = None
    ) -> None:
        """Update procedure status."""
        procedure_metadata = self.load_procedure_metadata(procedure_id)
        procedure_metadata.status = status
        procedure_metadata.waiting_on_message_id = waiting_on_message_id
        self.save_procedure_metadata(procedure_id, procedure_metadata)

    def get_state(self, procedure_id: str) -> dict[str, Any]:
        """Get mutable state dictionary."""
        procedure_metadata = self.load_procedure_metadata(procedure_id)
        return procedure_metadata.state

    def state_set(self, procedure_id: str, key: str, value: Any) -> None:
        """Set one state key while preserving the procedure's other state."""
        procedure_metadata = self.load_procedure_metadata(procedure_id)
        procedure_metadata.state[key] = _detach_lua_value(value)
        self.save_procedure_metadata(procedure_id, procedure_metadata)

    def set_state(self, procedure_id: str, state: dict[str, Any]) -> None:
        """Set mutable state dictionary."""
        procedure_metadata = self.load_procedure_metadata(procedure_id)
        procedure_metadata.state = state
        self.save_procedure_metadata(procedure_id, procedure_metadata)

    def _policy_event_file_path(self, procedure_id: str) -> Path:
        return self._safe_path(
            self.storage_dir, procedure_id, ".policy-events.jsonl", "procedure id"
        )

    def _policy_event_head_path(self, procedure_id: str) -> Path:
        return self.storage_dir / f"{procedure_id}.policy-events.head"

    def _read_policy_event_head(self, procedure_id: str) -> Optional[dict[str, Any]]:
        head_path = self._policy_event_head_path(procedure_id)
        try:
            return json.loads(head_path.read_text())
        except (OSError, json.JSONDecodeError):
            return None

    def _write_policy_event_head(self, procedure_id: str, head_digest: str, count: int) -> None:
        head_path = self._policy_event_head_path(procedure_id)
        temporary_path = head_path.with_name(head_path.name + ".writing")
        temporary_path.write_text(json.dumps({"mac": head_digest, "count": count}))
        os.replace(temporary_path, head_path)

    def _read_raw_policy_event_lines(self, procedure_id: str) -> list[dict[str, Any]]:
        policy_event_file_path = self._policy_event_file_path(procedure_id)
        if not policy_event_file_path.exists():
            return []
        try:
            with open(policy_event_file_path, "r") as file_handle:
                policy_event_lines = file_handle.read().splitlines()
        except (IOError, OSError) as error:
            raise RuntimeError(
                f"Failed to read policy event file {policy_event_file_path}: {error}"
            )
        policy_events = []
        for line_number, policy_event_line in enumerate(policy_event_lines, start=1):
            if not policy_event_line.strip():
                continue
            try:
                policy_events.append(json.loads(policy_event_line))
            except json.JSONDecodeError as error:
                if line_number == len(policy_event_lines):
                    break
                raise RuntimeError(
                    f"Failed to read policy event file {policy_event_file_path} "
                    f"at line {line_number}: {error}"
                )
        return policy_events

    def _chained_line_for(
        self, procedure_id: str, policy_event: dict[str, Any]
    ) -> tuple[str, Optional[str]]:
        key = state_integrity.integrity_key()
        if key is None:
            return json.dumps(policy_event, default=str), None
        head = self._read_policy_event_head(procedure_id)
        previous_digest = head.get("mac", "") if isinstance(head, dict) else ""
        chained_event = state_integrity.chain_entry(policy_event, previous_digest, key)
        return (
            json.dumps(chained_event),
            chained_event[state_integrity.CHAIN_DIGEST_FIELD_NAME],
        )

    def append_policy_event(self, procedure_id: str, policy_event: dict[str, Any]) -> None:
        policy_event_file_path = self._policy_event_file_path(procedure_id)
        try:
            with self._policy_event_file_lock:
                line_to_write, new_head_digest = self._chained_line_for(procedure_id, policy_event)
                with open_private_file(policy_event_file_path, "a") as file_handle:
                    file_handle.write(line_to_write + "\n")
                    file_handle.flush()
                    os.fsync(file_handle.fileno())
                if new_head_digest is not None:
                    head = self._read_policy_event_head(procedure_id)
                    previous_count = head.get("count", 0) if isinstance(head, dict) else 0
                    self._write_policy_event_head(procedure_id, new_head_digest, previous_count + 1)
        except (IOError, OSError) as error:
            raise RuntimeError(
                f"Failed to write policy event file {policy_event_file_path}: {error}"
            )

    def compact_policy_events(
        self, procedure_id: str, keep_policy_event: Callable[[dict[str, Any]], bool]
    ) -> int:
        """Atomically rewrite the policy event file keeping only the records the predicate keeps."""
        policy_event_file_path = self._policy_event_file_path(procedure_id)
        with self._policy_event_file_lock:
            if not policy_event_file_path.exists():
                return 0
            all_policy_events = self.load_policy_events(procedure_id)
            kept_policy_events = [
                policy_event
                for policy_event in all_policy_events
                if keep_policy_event(policy_event)
            ]
            removed_count = len(all_policy_events) - len(kept_policy_events)
            if removed_count == 0:
                return 0
            compacted_file_path = policy_event_file_path.with_name(
                policy_event_file_path.name + ".compacting"
            )
            key = state_integrity.integrity_key()
            try:
                previous_digest = ""
                with open_private_file(compacted_file_path, "w") as file_handle:
                    for policy_event in kept_policy_events:
                        if key is None:
                            file_handle.write(json.dumps(policy_event, default=str) + "\n")
                            continue
                        chained_event = state_integrity.chain_entry(
                            policy_event, previous_digest, key
                        )
                        previous_digest = chained_event[state_integrity.CHAIN_DIGEST_FIELD_NAME]
                        file_handle.write(json.dumps(chained_event) + "\n")
                    file_handle.flush()
                    os.fsync(file_handle.fileno())
                os.replace(compacted_file_path, policy_event_file_path)
                if key is not None:
                    if kept_policy_events:
                        self._write_policy_event_head(
                            procedure_id, previous_digest, len(kept_policy_events)
                        )
                    else:
                        self._policy_event_head_path(procedure_id).unlink(missing_ok=True)
            except (IOError, OSError) as error:
                raise RuntimeError(
                    f"Failed to compact policy event file {policy_event_file_path}: {error}"
                )
            return removed_count

    def load_policy_events(self, procedure_id: str) -> list[dict[str, Any]]:
        raw_policy_events = self._read_raw_policy_event_lines(procedure_id)
        return state_integrity.verified_chain_records(
            raw_policy_events,
            self._read_policy_event_head(procedure_id),
            str(self._policy_event_file_path(procedure_id)),
            accept_unverified_state=self.accept_unverified_state,
        )

    # Tracing & Debugging Methods

    def _load_index(self) -> dict[str, Any]:
        """Load the run index."""
        if not self.index_file.exists():
            return {}

        try:
            with open(self.index_file, "r") as f:
                return json.load(f)
        except (json.JSONDecodeError, IOError):
            return {}

    def _save_index(self, index: dict[str, Any]) -> None:
        """Save the run index."""
        try:
            with open_private_file(self.index_file, "w") as file_handle:
                json.dump(index, file_handle, indent=2, default=str)
        except (IOError, OSError) as error:
            raise RuntimeError(f"Failed to write index file: {error}")

    def _update_index(self, run: ExecutionRun) -> None:
        """Update index with run metadata."""
        index = self._load_index()

        index[run.run_id] = {
            "procedure_name": run.procedure_name,
            "file_path": run.file_path,
            "start_time": run.start_time.isoformat(),
            "status": run.status,
        }

        self._save_index(index)

    def save_run(self, run: ExecutionRun) -> None:
        """
        Save complete run data.

        Args:
            run: Execution run to save
        """
        run_path = self._safe_path(self.runs_dir, run.run_id, ".json", "run id")

        # Convert to dict with proper serialization
        data = run.model_dump()

        # Convert datetime objects to ISO strings
        if isinstance(data.get("start_time"), datetime):
            data["start_time"] = data["start_time"].isoformat()
        if data.get("end_time") and isinstance(data.get("end_time"), datetime):
            data["end_time"] = data["end_time"].isoformat()

        # Convert checkpoint timestamps
        for checkpoint in data.get("execution_log", []):
            if isinstance(checkpoint.get("timestamp"), datetime):
                checkpoint["timestamp"] = checkpoint["timestamp"].isoformat()

        try:
            with open_private_file(run_path, "w") as file_handle:
                json.dump(data, file_handle, indent=2, default=str)
        except (IOError, OSError) as error:
            raise RuntimeError(f"Failed to save run {run.run_id}: {error}")

        # Update index
        self._update_index(run)

    def load_run(self, run_id: str) -> ExecutionRun:
        """
        Load complete run data.

        Args:
            run_id: Run identifier

        Returns:
            Execution run

        Raises:
            FileNotFoundError: If run not found
        """
        run_path = self._safe_path(self.runs_dir, run_id, ".json", "run id")

        if not run_path.exists():
            raise FileNotFoundError(f"Run {run_id} not found")

        try:
            with open(run_path, "r") as file_handle:
                data = json.load(file_handle)
        except (json.JSONDecodeError, IOError) as error:
            raise RuntimeError(f"Failed to load run {run_id}: {error}")

        # Convert timestamps back to datetime objects
        if data.get("start_time"):
            data["start_time"] = datetime.fromisoformat(data["start_time"])
        if data.get("end_time"):
            data["end_time"] = datetime.fromisoformat(data["end_time"])

        # Convert checkpoint timestamps and rebuild CheckpointEntry objects
        execution_log = []
        for checkpoint_data in data.get("execution_log", []):
            if checkpoint_data.get("timestamp"):
                checkpoint_data["timestamp"] = datetime.fromisoformat(checkpoint_data["timestamp"])

            # Rebuild SourceLocation if present
            if checkpoint_data.get("source_location"):
                checkpoint_data["source_location"] = SourceLocation(
                    **checkpoint_data["source_location"]
                )

            execution_log.append(CheckpointEntry(**checkpoint_data))

        data["execution_log"] = execution_log

        # Rebuild Breakpoint objects
        breakpoints = []
        for breakpoint_data in data.get("breakpoints", []):
            breakpoints.append(Breakpoint(**breakpoint_data))

        data["breakpoints"] = breakpoints

        return ExecutionRun(**data)

    def list_runs(self, procedure_name: Optional[str] = None) -> list[ExecutionRun]:
        """
        List all runs, optionally filtered by procedure name.

        Args:
            procedure_name: Optional procedure name filter

        Returns:
            List of execution runs, sorted by start time (newest first)
        """
        index = self._load_index()

        # Filter by procedure name if specified
        if procedure_name:
            run_ids = [
                run_id
                for run_id, info in index.items()
                if info.get("procedure_name") == procedure_name
            ]
        else:
            run_ids = list(index.keys())

        # Load all matching runs
        runs = []
        for run_id in run_ids:
            try:
                runs.append(self.load_run(run_id))
            except (FileNotFoundError, RuntimeError):
                # Skip corrupted or missing runs
                continue

        # Sort by start time (newest first)
        runs.sort(key=lambda r: r.start_time, reverse=True)

        return runs

    def save_breakpoints(self, procedure_name: str, breakpoints: list[Breakpoint]) -> None:
        """
        Save breakpoints for a procedure.

        Args:
            procedure_name: Procedure name
            breakpoints: List of breakpoints
        """
        bp_path = self._safe_path(self.breakpoints_dir, procedure_name, ".json", "procedure name")

        data = [bp.model_dump() for bp in breakpoints]

        try:
            with open_private_file(bp_path, "w") as file_handle:
                json.dump(data, file_handle, indent=2)
        except (IOError, OSError) as error:
            raise RuntimeError(f"Failed to save breakpoints for {procedure_name}: {error}")

    def load_breakpoints(self, procedure_name: str) -> list[Breakpoint]:
        """
        Load breakpoints for a procedure.

        Args:
            procedure_name: Procedure name

        Returns:
            List of breakpoints
        """
        bp_path = self._safe_path(self.breakpoints_dir, procedure_name, ".json", "procedure name")

        if not bp_path.exists():
            return []

        try:
            with open(bp_path, "r") as file_handle:
                data = json.load(file_handle)
        except (json.JSONDecodeError, IOError):
            return []

        return [Breakpoint(**bp_data) for bp_data in data]
