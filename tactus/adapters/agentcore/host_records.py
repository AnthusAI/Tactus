"""Ordered, typed records a host keeps next to a procedure run.

AgentCoreMemoryStorage keeps them as Memory events. InProcessHostRecordLog keeps them in
the runtime session's memory, for runs that have no Memory resource.
"""

import copy
from typing import Any, Dict, List, Protocol, Tuple

HUMAN_REQUEST_RECORD_TYPE = "human_request"
HUMAN_RESPONSE_RECORD_TYPE = "human_response"
CHILD_STARTED_RECORD_TYPE = "child_started"
CHILD_RESULT_RECORD_TYPE = "child_result"
PARENT_LINK_RECORD_TYPE = "parent_link"
INVOCATION_INPUT_RECORD_TYPE = "invocation_input"


class HostRecordLog(Protocol):
    def append_record(self, procedure_id: str, record_type: str, record: Dict[str, Any]) -> None:
        return None

    def load_records(self, procedure_id: str, record_type: str) -> List[Dict[str, Any]]:
        return []


class InProcessHostRecordLog:
    def __init__(self) -> None:
        self._records: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}

    def append_record(self, procedure_id: str, record_type: str, record: Dict[str, Any]) -> None:
        self._records.setdefault((procedure_id, record_type), []).append(copy.deepcopy(record))

    def load_records(self, procedure_id: str, record_type: str) -> List[Dict[str, Any]]:
        return copy.deepcopy(self._records.get((procedure_id, record_type), []))


def host_record_log_for(storage_backend: Any) -> HostRecordLog:
    if callable(getattr(storage_backend, "append_record", None)):
        return storage_backend
    return InProcessHostRecordLog()
