"""Stores procedure checkpoints and policy history as AgentCore Memory events.

AgentCore Memory events are immutable and append-only, ordered per actor and session. A
procedure maps onto one session. Two kinds of record are written:

- Snapshots of the whole procedure metadata, compressed. A snapshot too large for one event is split
  across several chunk events and becomes visible only when its commit event is written,
  so a reader never sees a half-written snapshot.
- Host records (policy events, human requests and responses, child results), one event
  each, so the Dogwood policy history is also an audit trail that can be read back in order.

Verified against real AgentCore Memory (2026-12): one JSON payload is limited to 102,400
bytes including its content wrapper, ListEvents returns newest events first, and events
cannot be updated.
"""

import base64
import hashlib
import json
import re
import time
import uuid
import zlib
from typing import Any, Dict, List, Optional

from tactus.adapters.agentcore.metadata_codec import (
    decode_procedure_metadata,
    encode_procedure_metadata,
)
from tactus.adapters.tenant_scope import resolve_tenant_scope
from tactus.protocols.models import ProcedureMetadata

AGENTCORE_JSON_PAYLOAD_LIMIT_BYTES = 102_400
SNAPSHOT_CHUNK_CHARACTER_BUDGET = 60_000
LIST_EVENTS_PAGE_SIZE = 100
MAXIMUM_SESSION_IDENTIFIER_LENGTH = 100
ACTOR_SAFE_SCOPE_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")

RECORD_TYPE_METADATA_KEY = "record_type"
SNAPSHOT_RECORD_TYPE = "snapshot_chunk"
SNAPSHOT_COMMIT_RECORD_TYPE = "snapshot_commit"
POLICY_EVENT_RECORD_TYPE = "policy_event"
SNAPSHOT_ID_METADATA_KEY = "snapshot_id"
PLAIN_ENCODING = "json"
COMPRESSED_ENCODING = "zlib+base64"


class AgentCoreMemoryStorageError(RuntimeError):
    pass


def session_identifier_for_procedure(procedure_id: str) -> str:
    if (
        re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", procedure_id)
        and len(procedure_id) <= MAXIMUM_SESSION_IDENTIFIER_LENGTH
    ):
        return procedure_id
    digest = hashlib.sha256(procedure_id.encode("utf-8")).hexdigest()[:32]
    readable_prefix = re.sub(r"[^a-zA-Z0-9_-]", "-", procedure_id).strip("-_")[:40] or "procedure"
    return f"{readable_prefix}-{digest}"[:MAXIMUM_SESSION_IDENTIFIER_LENGTH]


def split_text_into_chunks(text: str, character_budget: int) -> List[str]:
    return [
        text[start : start + character_budget] for start in range(0, len(text), character_budget)
    ] or [""]


def encode_snapshot_text(document_text: str) -> str:
    compressed_bytes = zlib.compress(document_text.encode("utf-8"), level=6)
    return base64.b64encode(compressed_bytes).decode("ascii")


def decode_snapshot_text(encoded_text: str, encoding: str) -> str:
    if encoding == PLAIN_ENCODING:
        return encoded_text
    if encoding == COMPRESSED_ENCODING:
        return zlib.decompress(base64.b64decode(encoded_text)).decode("utf-8")
    raise AgentCoreMemoryStorageError(f"unknown snapshot encoding {encoding!r}")


def _json_payload(content: Dict[str, Any]) -> List[Dict[str, Any]]:
    serialized_size = len(json.dumps({"content": content}).encode("utf-8"))
    if serialized_size > AGENTCORE_JSON_PAYLOAD_LIMIT_BYTES:
        raise AgentCoreMemoryStorageError(
            f"a record of {serialized_size} bytes exceeds the AgentCore JSON payload limit"
        )
    return [{"json": {"content": content}}]


class AgentCoreMemoryStorage:
    """With a tenant scope the AgentCore actor id becomes `<actor_id>-tenant-<scope>`, and
    AgentCore keeps events per actor and session, so scopes never share a session."""

    def __init__(
        self,
        memory_id: str,
        *,
        actor_id: str = "tactus",
        client: Optional[Any] = None,
        region_name: Optional[str] = None,
        tenant_scope: Optional[str] = None,
        require_tenant_scope: bool = False,
    ):
        resolved_scope = resolve_tenant_scope(
            tenant_scope, "AgentCoreMemoryStorage", require_tenant_scope
        )
        if resolved_scope is not None:
            if not ACTOR_SAFE_SCOPE_PATTERN.fullmatch(resolved_scope):
                raise AgentCoreMemoryStorageError(
                    "an AgentCore tenant scope may contain only letters, digits, '_' and '-'"
                )
            actor_id = f"{actor_id}-tenant-{resolved_scope}"
        if client is None:
            import boto3

            client = boto3.client("bedrock-agentcore", region_name=region_name)
        self._memory_id = memory_id
        self._actor_id = actor_id
        self._client = client
        self._last_event_timestamp_milliseconds = 0
        self._record_sequence_by_session_and_type: Dict[tuple, int] = {}
        self._last_saved_document_by_session: Dict[str, str] = {}

    def _next_event_timestamp(self) -> float:
        milliseconds = max(int(time.time() * 1000), self._last_event_timestamp_milliseconds + 1)
        self._last_event_timestamp_milliseconds = milliseconds
        return milliseconds / 1000.0

    def _create_event(
        self,
        session_identifier: str,
        content: Dict[str, Any],
        metadata: Dict[str, str],
    ) -> None:
        self._client.create_event(
            memoryId=self._memory_id,
            actorId=self._actor_id,
            sessionId=session_identifier,
            eventTimestamp=self._next_event_timestamp(),
            payload=_json_payload(content),
            metadata={key: {"stringValue": value} for key, value in metadata.items()},
        )

    def _list_events(
        self, session_identifier: str, metadata_key: str, metadata_value: str
    ) -> List[Dict[str, Any]]:
        collected_events: List[Dict[str, Any]] = []
        next_token: Optional[str] = None
        while True:
            request: Dict[str, Any] = {
                "memoryId": self._memory_id,
                "actorId": self._actor_id,
                "sessionId": session_identifier,
                "includePayloads": True,
                "maxResults": LIST_EVENTS_PAGE_SIZE,
                "filter": {
                    "eventMetadata": [
                        {
                            "left": {"metadataKey": metadata_key},
                            "operator": "EQUALS_TO",
                            "right": {"metadataValue": {"stringValue": metadata_value}},
                        }
                    ]
                },
            }
            if next_token:
                request["nextToken"] = next_token
            response = self._client.list_events(**request)
            collected_events.extend(response.get("events", []))
            next_token = response.get("nextToken")
            if not next_token:
                return collected_events

    @staticmethod
    def _content_of(event: Dict[str, Any]) -> Dict[str, Any]:
        for payload_item in event.get("payload", []):
            if "json" in payload_item:
                return payload_item["json"]["content"]
        raise AgentCoreMemoryStorageError(f"event {event.get('eventId')} has no JSON payload")

    def load_procedure_metadata(self, procedure_id: str) -> ProcedureMetadata:
        session_identifier = session_identifier_for_procedure(procedure_id)
        commit_events = self._list_events(
            session_identifier, RECORD_TYPE_METADATA_KEY, SNAPSHOT_COMMIT_RECORD_TYPE
        )
        if not commit_events:
            return ProcedureMetadata(procedure_id=procedure_id)
        newest_commit = max(commit_events, key=lambda event: event["eventTimestamp"])
        commit_content = self._content_of(newest_commit)
        chunk_events = self._list_events(
            session_identifier, SNAPSHOT_ID_METADATA_KEY, commit_content["snapshot_id"]
        )
        chunks_by_index: Dict[int, str] = {}
        for chunk_event in chunk_events:
            chunk_content = self._content_of(chunk_event)
            if "chunk_index" in chunk_content:
                chunks_by_index[chunk_content["chunk_index"]] = chunk_content["text"]
        expected_chunk_count = commit_content["chunk_count"]
        if sorted(chunks_by_index) != list(range(expected_chunk_count)):
            raise AgentCoreMemoryStorageError(
                f"snapshot {commit_content['snapshot_id']} of {procedure_id} is missing chunks"
            )
        encoded_text = "".join(chunks_by_index[index] for index in range(expected_chunk_count))
        document_text = decode_snapshot_text(
            encoded_text, commit_content.get("encoding", PLAIN_ENCODING)
        )
        return decode_procedure_metadata(json.loads(document_text))

    def save_procedure_metadata(self, procedure_id: str, metadata: ProcedureMetadata) -> None:
        session_identifier = session_identifier_for_procedure(procedure_id)
        document_text = json.dumps(encode_procedure_metadata(metadata))
        if self._last_saved_document_by_session.get(session_identifier) == document_text:
            return
        encoded_text = encode_snapshot_text(document_text)
        chunks = split_text_into_chunks(encoded_text, SNAPSHOT_CHUNK_CHARACTER_BUDGET)
        snapshot_id = uuid.uuid4().hex
        for chunk_index, chunk_text in enumerate(chunks):
            self._create_event(
                session_identifier,
                {"chunk_index": chunk_index, "text": chunk_text},
                {
                    RECORD_TYPE_METADATA_KEY: SNAPSHOT_RECORD_TYPE,
                    SNAPSHOT_ID_METADATA_KEY: snapshot_id,
                },
            )
        self._create_event(
            session_identifier,
            {
                "snapshot_id": snapshot_id,
                "chunk_count": len(chunks),
                "encoding": COMPRESSED_ENCODING,
            },
            {RECORD_TYPE_METADATA_KEY: SNAPSHOT_COMMIT_RECORD_TYPE},
        )
        self._last_saved_document_by_session[session_identifier] = document_text

    def update_procedure_status(
        self, procedure_id: str, status: str, waiting_on_message_id: Optional[str] = None
    ) -> None:
        procedure_metadata = self.load_procedure_metadata(procedure_id)
        procedure_metadata.status = status
        procedure_metadata.waiting_on_message_id = waiting_on_message_id
        self.save_procedure_metadata(procedure_id, procedure_metadata)

    def get_state(self, procedure_id: str) -> Dict[str, Any]:
        return self.load_procedure_metadata(procedure_id).state

    def set_state(self, procedure_id: str, state: Dict[str, Any]) -> None:
        procedure_metadata = self.load_procedure_metadata(procedure_id)
        procedure_metadata.state = state
        self.save_procedure_metadata(procedure_id, procedure_metadata)

    def state_set(self, procedure_id: str, key: str, value: Any) -> None:
        procedure_metadata = self.load_procedure_metadata(procedure_id)
        procedure_metadata.state[key] = value
        self.save_procedure_metadata(procedure_id, procedure_metadata)

    def append_record(self, procedure_id: str, record_type: str, record: Dict[str, Any]) -> None:
        session_identifier = session_identifier_for_procedure(procedure_id)
        sequence_key = (session_identifier, record_type)
        if sequence_key not in self._record_sequence_by_session_and_type:
            self._record_sequence_by_session_and_type[sequence_key] = len(
                self.load_records(procedure_id, record_type)
            )
        sequence_number = self._record_sequence_by_session_and_type[sequence_key]
        self._record_sequence_by_session_and_type[sequence_key] = sequence_number + 1
        self._create_event(
            session_identifier,
            {"sequence_number": sequence_number, "record": record},
            {RECORD_TYPE_METADATA_KEY: record_type},
        )

    def load_records(self, procedure_id: str, record_type: str) -> List[Dict[str, Any]]:
        session_identifier = session_identifier_for_procedure(procedure_id)
        contents = [
            self._content_of(event)
            for event in self._list_events(
                session_identifier, RECORD_TYPE_METADATA_KEY, record_type
            )
        ]
        contents.sort(key=lambda content: content["sequence_number"])
        return [content["record"] for content in contents]

    def append_policy_event(self, procedure_id: str, policy_event: Dict[str, Any]) -> None:
        self.append_record(procedure_id, POLICY_EVENT_RECORD_TYPE, policy_event)

    def load_policy_events(self, procedure_id: str) -> List[Dict[str, Any]]:
        return self.load_records(procedure_id, POLICY_EVENT_RECORD_TYPE)
