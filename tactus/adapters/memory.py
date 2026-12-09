"""
In-memory storage backend for Tactus.

Simple implementation that stores all data in memory (RAM).
Useful for testing and simple CLI workflows that don't need persistence.
"""

import copy
from typing import Optional, Any, Callable, Dict, List

from tactus.protocols.models import ProcedureMetadata


def _detach_lua_value(value: Any) -> Any:
    """Convert Lua table-like values into runtime-independent Python values."""
    if hasattr(value, "items") and not isinstance(value, dict):
        items = list(value.items())
        keys = [key for key, _ in items]
        if keys and all(isinstance(key, (int, float)) for key in keys):
            integer_keys = sorted(int(key) for key in keys)
            if integer_keys == list(range(1, len(integer_keys) + 1)):
                return [_detach_lua_value(value[key]) for key in integer_keys]
        return {key: _detach_lua_value(item) for key, item in items}
    if isinstance(value, dict):
        return {key: _detach_lua_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_detach_lua_value(item) for item in value]
    return value


class MemoryStorage:
    """
    In-memory storage backend.

    All data stored in Python dicts - lost when process exits.
    """

    def __init__(self):
        """Initialize in-memory storage."""
        self._procedures: Dict[str, ProcedureMetadata] = {}
        self._policy_events_by_procedure_id: Dict[str, List[Dict[str, Any]]] = {}

    def load_procedure_metadata(self, procedure_id: str) -> ProcedureMetadata:
        """Load procedure metadata from memory."""
        if procedure_id not in self._procedures:
            # Create new metadata if doesn't exist
            self._procedures[procedure_id] = ProcedureMetadata(procedure_id=procedure_id)
        return self._procedures[procedure_id]

    def save_procedure_metadata(self, procedure_id: str, metadata: ProcedureMetadata) -> None:
        """Save procedure metadata to memory."""
        self._procedures[procedure_id] = metadata

    def update_procedure_status(
        self, procedure_id: str, status: str, waiting_on_message_id: Optional[str] = None
    ) -> None:
        """Update procedure status."""
        procedure_metadata = self.load_procedure_metadata(procedure_id)
        procedure_metadata.status = status
        procedure_metadata.waiting_on_message_id = waiting_on_message_id
        self.save_procedure_metadata(procedure_id, procedure_metadata)

    def get_state(self, procedure_id: str) -> Dict[str, Any]:
        """Get mutable state dictionary."""
        procedure_metadata = self.load_procedure_metadata(procedure_id)
        return procedure_metadata.state

    def set_state(self, procedure_id: str, state: Dict[str, Any]) -> None:
        """Set mutable state dictionary."""
        procedure_metadata = self.load_procedure_metadata(procedure_id)
        procedure_metadata.state = state
        self.save_procedure_metadata(procedure_id, procedure_metadata)

    def state_set(self, procedure_id: str, key: str, value: Any) -> None:
        """Set one state key while preserving the procedure's other state."""
        procedure_metadata = self.load_procedure_metadata(procedure_id)
        procedure_metadata.state[key] = _detach_lua_value(value)
        self.save_procedure_metadata(procedure_id, procedure_metadata)

    def append_policy_event(self, procedure_id: str, policy_event: Dict[str, Any]) -> None:
        self._policy_events_by_procedure_id.setdefault(procedure_id, []).append(
            copy.deepcopy(policy_event)
        )

    def compact_policy_events(
        self, procedure_id: str, keep_policy_event: Callable[[Dict[str, Any]], bool]
    ) -> int:
        all_policy_events = self._policy_events_by_procedure_id.get(procedure_id, [])
        kept_policy_events = [
            policy_event for policy_event in all_policy_events if keep_policy_event(policy_event)
        ]
        removed_count = len(all_policy_events) - len(kept_policy_events)
        if removed_count:
            self._policy_events_by_procedure_id[procedure_id] = kept_policy_events
        return removed_count

    def load_policy_events(self, procedure_id: str) -> List[Dict[str, Any]]:
        return copy.deepcopy(self._policy_events_by_procedure_id.get(procedure_id, []))
