"""Procedure.await_children with children that are other AgentCore runtime sessions.

Each child reference is a table with a required id, an optional payload and an optional
runtime_arn (default: the parent's own runtime). The first replay of the wait starts every
child that has not been started. A child tells its parent when it finishes by invoking the
parent's session with a child_result resume event, and the parent then replays the wait.
"""

import hashlib
import json
from typing import Any, Dict, List, Optional, Protocol

from tactus.adapters.agentcore.host_records import (
    CHILD_RESULT_RECORD_TYPE,
    CHILD_STARTED_RECORD_TYPE,
    HostRecordLog,
)

CHILD_SUCCEEDED_STATUS = "succeeded"
CHILD_FAILED_STATUS = "failed"
CHILD_PENDING_STATUS = "pending"
MINIMUM_RUNTIME_SESSION_ID_LENGTH = 33
DEFAULT_MAXIMUM_CHILD_DEPTH = 3
DEFAULT_MAXIMUM_CHILDREN_PER_WAIT = 20


class ChildLimitExceededError(RuntimeError):
    pass


class ChildStarter(Protocol):
    def start(
        self,
        parent_procedure_id: str,
        parent_session_id: str,
        child_reference: Dict[str, Any],
        child_depth: int,
    ) -> None:
        return None


def child_session_id(parent_session_id: str, child_id: str) -> str:
    digest = hashlib.sha256(f"{parent_session_id}/{child_id}".encode("utf-8")).hexdigest()
    return f"child-{digest[:40]}"


class AgentCoreRuntimeChildStarter:
    def __init__(self, parent_runtime_arn: str, *, client: Optional[Any] = None, region_name=None):
        if client is None:
            import boto3

            client = boto3.client("bedrock-agentcore", region_name=region_name)
        self._parent_runtime_arn = parent_runtime_arn
        self._client = client

    def start(
        self,
        parent_procedure_id: str,
        parent_session_id: str,
        child_reference: Dict[str, Any],
        child_depth: int,
    ) -> None:
        payload = {
            "input": child_reference.get("payload", {}),
            "parent": {
                "runtime_arn": self._parent_runtime_arn,
                "session_id": parent_session_id,
                "child_id": child_reference["id"],
                "depth": child_depth,
            },
        }
        self._client.invoke_agent_runtime(
            agentRuntimeArn=child_reference.get("runtime_arn") or self._parent_runtime_arn,
            runtimeSessionId=child_session_id(parent_session_id, child_reference["id"]),
            payload=json.dumps(payload).encode("utf-8"),
        )


class ParentNotifier:
    def __init__(self, *, client: Optional[Any] = None, region_name=None):
        if client is None:
            import boto3

            client = boto3.client("bedrock-agentcore", region_name=region_name)
        self._client = client

    def notify_parent(self, parent_link: Dict[str, Any], outcome: Dict[str, Any]) -> None:
        succeeded = outcome["status"] == "COMPLETED"
        event: Dict[str, Any] = {
            "kind": "child_result",
            "id": parent_link["child_id"],
            "status": CHILD_SUCCEEDED_STATUS if succeeded else CHILD_FAILED_STATUS,
        }
        if succeeded:
            event["result"] = outcome.get("result")
        else:
            event["error"] = outcome.get("error", "child did not complete")
        self._client.invoke_agent_runtime(
            agentRuntimeArn=parent_link["runtime_arn"],
            runtimeSessionId=parent_link["session_id"],
            payload=json.dumps({"resume": [event]}).encode("utf-8"),
        )


class AgentCoreChildResolver:
    def __init__(
        self,
        procedure_id: str,
        runtime_session_id: str,
        host_records: HostRecordLog,
        child_starter: ChildStarter,
        *,
        depth: int = 0,
        maximum_depth: int = DEFAULT_MAXIMUM_CHILD_DEPTH,
        maximum_children_per_wait: int = DEFAULT_MAXIMUM_CHILDREN_PER_WAIT,
    ):
        self._procedure_id = procedure_id
        self._runtime_session_id = runtime_session_id
        self._host_records = host_records
        self._child_starter = child_starter
        self._depth = depth
        self._maximum_depth = maximum_depth
        self._maximum_children_per_wait = maximum_children_per_wait

    def __call__(self, request: Dict[str, Any]) -> Dict[str, Any]:
        results_by_id = {
            record["id"]: record
            for record in self._host_records.load_records(
                self._procedure_id, CHILD_RESULT_RECORD_TYPE
            )
        }
        started_ids = {
            record["id"]
            for record in self._host_records.load_records(
                self._procedure_id, CHILD_STARTED_RECORD_TYPE
            )
        }
        if len(request["children"]) > self._maximum_children_per_wait:
            raise ChildLimitExceededError(
                f"a wait of {len(request['children'])} children exceeds the limit of "
                f"{self._maximum_children_per_wait}"
            )
        snapshots: List[Dict[str, Any]] = []
        for child_reference in request["children"]:
            child_id = child_reference["id"]
            if child_id in results_by_id:
                snapshots.append(self._terminal_snapshot(results_by_id[child_id]))
                continue
            if child_id not in started_ids:
                if self._depth >= self._maximum_depth:
                    raise ChildLimitExceededError(
                        f"children may be nested at most {self._maximum_depth} deep"
                    )
                self._host_records.append_record(
                    self._procedure_id, CHILD_STARTED_RECORD_TYPE, {"id": child_id}
                )
                self._child_starter.start(
                    self._procedure_id, self._runtime_session_id, child_reference, self._depth + 1
                )
            snapshots.append({"id": child_id, "terminal": False, "status": CHILD_PENDING_STATUS})
        return {"children": snapshots, "complete": all(item["terminal"] for item in snapshots)}

    @staticmethod
    def _terminal_snapshot(result_record: Dict[str, Any]) -> Dict[str, Any]:
        snapshot = {"id": result_record["id"], "terminal": True, "status": result_record["status"]}
        for key in ("result", "error"):
            if key in result_record:
                snapshot[key] = result_record[key]
        return snapshot
