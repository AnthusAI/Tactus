"""Stores procedure checkpoints and policy history as AgentCore Memory events.

AgentCore Memory events are immutable and append-only, ordered per actor and session. A
procedure maps onto one session. Two kinds of record are written:

- A full snapshot of the whole procedure metadata, compressed. A snapshot too large for one event
  is split across several chunk events and becomes visible only when its commit event is
  written, so a reader never sees a half-written snapshot.
- Small delta events written after a snapshot: only the checkpoints, state keys and status that
  changed since the previous save. A new full snapshot is written when the deltas since the
  last one outgrow it (or number too many), so the bytes written stay close to linear in the
  number of saved steps. A reader loads the newest committed snapshot and applies the
  deltas that belong to it in sequence order.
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
from dataclasses import dataclass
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
MAXIMUM_DELTA_EVENTS_PER_SNAPSHOT = 200
MINIMUM_DELTA_CHARACTERS_BEFORE_SNAPSHOT = 8_000

RECORD_TYPE_METADATA_KEY = "record_type"
SNAPSHOT_RECORD_TYPE = "snapshot_chunk"
SNAPSHOT_COMMIT_RECORD_TYPE = "snapshot_commit"
SNAPSHOT_DELTA_RECORD_TYPE = "snapshot_delta"
POLICY_EVENT_RECORD_TYPE = "policy_event"
SNAPSHOT_ID_METADATA_KEY = "snapshot_id"
PLAIN_ENCODING = "json"
COMPRESSED_ENCODING = "zlib+base64"

SCALAR_DOCUMENT_FIELDS = ("procedure_id", "replay_index", "status", "waiting_on_message_id")
KEYED_DOCUMENT_FIELDS = ("state", "lua_state", "agent_histories", "paused_procedure_source")
EXECUTION_LOG_FIELD = "execution_log"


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


def compute_metadata_delta(
    baseline_document: Dict[str, Any], new_document: Dict[str, Any]
) -> Dict[str, Any]:
    delta: Dict[str, Any] = {}
    changed_scalars = {
        field_name: new_document[field_name]
        for field_name in SCALAR_DOCUMENT_FIELDS
        if field_name in new_document
        and (
            field_name not in baseline_document
            or baseline_document[field_name] != new_document[field_name]
        )
    }
    if changed_scalars:
        delta["fields"] = changed_scalars
    baseline_log = baseline_document.get(EXECUTION_LOG_FIELD, [])
    new_log = new_document.get(EXECUTION_LOG_FIELD, [])
    changed_entries = [
        [position, entry]
        for position, entry in enumerate(new_log)
        if position >= len(baseline_log) or baseline_log[position] != entry
    ]
    if changed_entries or len(new_log) != len(baseline_log):
        delta[EXECUTION_LOG_FIELD] = {"length": len(new_log), "changed": changed_entries}
    for field_name in KEYED_DOCUMENT_FIELDS:
        baseline_mapping = baseline_document.get(field_name, {})
        new_mapping = new_document.get(field_name, {})
        values_set = {
            key: value
            for key, value in new_mapping.items()
            if key not in baseline_mapping or baseline_mapping[key] != value
        }
        keys_removed = [key for key in baseline_mapping if key not in new_mapping]
        if values_set or keys_removed:
            delta[field_name] = {"set": values_set, "removed": keys_removed}
    return delta


def apply_metadata_delta(document: Dict[str, Any], delta: Dict[str, Any]) -> Dict[str, Any]:
    updated_document = dict(document)
    updated_document.update(delta.get("fields", {}))
    if EXECUTION_LOG_FIELD in delta:
        log_delta = delta[EXECUTION_LOG_FIELD]
        updated_log = list(updated_document.get(EXECUTION_LOG_FIELD, []))[: log_delta["length"]]
        for position, entry in sorted(log_delta["changed"], key=lambda change: change[0]):
            if position < len(updated_log):
                updated_log[position] = entry
            elif position == len(updated_log):
                updated_log.append(entry)
            else:
                raise AgentCoreMemoryStorageError(
                    f"a delta writes checkpoint {position} past the end of the saved steps"
                )
        updated_document[EXECUTION_LOG_FIELD] = updated_log
    for field_name in KEYED_DOCUMENT_FIELDS:
        if field_name in delta:
            updated_mapping = dict(updated_document.get(field_name, {}))
            updated_mapping.update(delta[field_name]["set"])
            for removed_key in delta[field_name]["removed"]:
                updated_mapping.pop(removed_key, None)
            updated_document[field_name] = updated_mapping
    return updated_document


def encode_delta_text(delta: Dict[str, Any]) -> tuple:
    plain_text = json.dumps(delta)
    compressed_text = encode_snapshot_text(plain_text)
    if len(plain_text) <= len(compressed_text):
        return plain_text, PLAIN_ENCODING
    return compressed_text, COMPRESSED_ENCODING


@dataclass
class ProcedureStatusReport:
    status: str
    waiting_on_message_id: Optional[str]
    checkpoint_count: int


@dataclass
class _SessionProgress:
    snapshot_identifier: str
    baseline_document: Dict[str, Any]
    snapshot_character_count: int
    next_delta_sequence: int
    delta_character_count: int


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
        self._progress_by_session: Dict[str, _SessionProgress] = {}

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

    def _read_stored_progress(self, session_identifier: str) -> Optional[_SessionProgress]:
        commit_events = self._list_events(
            session_identifier, RECORD_TYPE_METADATA_KEY, SNAPSHOT_COMMIT_RECORD_TYPE
        )
        if not commit_events:
            return None
        newest_commit = max(commit_events, key=lambda event: event["eventTimestamp"])
        commit_content = self._content_of(newest_commit)
        snapshot_identifier = commit_content["snapshot_id"]
        related_events = sorted(
            self._list_events(session_identifier, SNAPSHOT_ID_METADATA_KEY, snapshot_identifier),
            key=lambda event: event["eventTimestamp"],
        )
        chunks_by_index: Dict[int, str] = {}
        deltas_by_sequence: Dict[int, Dict[str, Any]] = {}
        for related_event in related_events:
            related_content = self._content_of(related_event)
            if "chunk_index" in related_content:
                chunks_by_index[related_content["chunk_index"]] = related_content["text"]
            elif "delta_sequence" in related_content:
                deltas_by_sequence[related_content["delta_sequence"]] = related_content
        expected_chunk_count = commit_content["chunk_count"]
        if sorted(chunks_by_index) != list(range(expected_chunk_count)):
            raise AgentCoreMemoryStorageError(
                f"snapshot {snapshot_identifier} of {session_identifier} is missing chunks"
            )
        encoded_text = "".join(chunks_by_index[index] for index in range(expected_chunk_count))
        document = json.loads(
            decode_snapshot_text(encoded_text, commit_content.get("encoding", PLAIN_ENCODING))
        )
        next_delta_sequence = 0
        delta_character_count = 0
        while next_delta_sequence in deltas_by_sequence:
            delta_content = deltas_by_sequence[next_delta_sequence]
            delta = json.loads(
                decode_snapshot_text(
                    delta_content["text"], delta_content.get("encoding", PLAIN_ENCODING)
                )
            )
            document = apply_metadata_delta(document, delta)
            delta_character_count += len(delta_content["text"])
            next_delta_sequence += 1
        return _SessionProgress(
            snapshot_identifier=snapshot_identifier,
            baseline_document=document,
            snapshot_character_count=len(encoded_text),
            next_delta_sequence=next_delta_sequence,
            delta_character_count=delta_character_count,
        )

    def _refresh_progress(self, session_identifier: str) -> Optional[_SessionProgress]:
        progress = self._read_stored_progress(session_identifier)
        if progress is None:
            self._progress_by_session.pop(session_identifier, None)
        else:
            self._progress_by_session[session_identifier] = progress
        return progress

    def load_procedure_metadata(self, procedure_id: str) -> ProcedureMetadata:
        session_identifier = session_identifier_for_procedure(procedure_id)
        progress = self._refresh_progress(session_identifier)
        if progress is None:
            return ProcedureMetadata(procedure_id=procedure_id)
        return decode_procedure_metadata(progress.baseline_document)

    def read_procedure_status(self, procedure_id: str) -> Optional[ProcedureStatusReport]:
        progress = self._refresh_progress(session_identifier_for_procedure(procedure_id))
        if progress is None:
            return None
        document = progress.baseline_document
        return ProcedureStatusReport(
            status=document.get("status", "RUNNING"),
            waiting_on_message_id=document.get("waiting_on_message_id"),
            checkpoint_count=len(document.get(EXECUTION_LOG_FIELD, [])),
        )

    def _write_full_snapshot(self, session_identifier: str, document: Dict[str, Any]) -> None:
        encoded_text = encode_snapshot_text(json.dumps(document))
        chunks = split_text_into_chunks(encoded_text, SNAPSHOT_CHUNK_CHARACTER_BUDGET)
        snapshot_identifier = uuid.uuid4().hex
        for chunk_index, chunk_text in enumerate(chunks):
            self._create_event(
                session_identifier,
                {"chunk_index": chunk_index, "text": chunk_text},
                {
                    RECORD_TYPE_METADATA_KEY: SNAPSHOT_RECORD_TYPE,
                    SNAPSHOT_ID_METADATA_KEY: snapshot_identifier,
                },
            )
        self._create_event(
            session_identifier,
            {
                "snapshot_id": snapshot_identifier,
                "chunk_count": len(chunks),
                "encoding": COMPRESSED_ENCODING,
            },
            {RECORD_TYPE_METADATA_KEY: SNAPSHOT_COMMIT_RECORD_TYPE},
        )
        self._progress_by_session[session_identifier] = _SessionProgress(
            snapshot_identifier=snapshot_identifier,
            baseline_document=document,
            snapshot_character_count=len(encoded_text),
            next_delta_sequence=0,
            delta_character_count=0,
        )

    @staticmethod
    def _delta_should_become_snapshot(progress: _SessionProgress, delta_characters: int) -> bool:
        if delta_characters > SNAPSHOT_CHUNK_CHARACTER_BUDGET:
            return True
        if progress.next_delta_sequence >= MAXIMUM_DELTA_EVENTS_PER_SNAPSHOT:
            return True
        outgrown_characters = max(
            progress.snapshot_character_count, MINIMUM_DELTA_CHARACTERS_BEFORE_SNAPSHOT
        )
        return progress.delta_character_count + delta_characters > outgrown_characters

    def _persist_document(self, session_identifier: str, document: Dict[str, Any]) -> None:
        progress = self._progress_by_session.get(session_identifier)
        if progress is None:
            self._write_full_snapshot(session_identifier, document)
            return
        delta = compute_metadata_delta(progress.baseline_document, document)
        if not delta:
            return
        delta_text, delta_encoding = encode_delta_text(delta)
        if self._delta_should_become_snapshot(progress, len(delta_text)):
            self._write_full_snapshot(session_identifier, document)
            return
        self._create_event(
            session_identifier,
            {
                "snapshot_id": progress.snapshot_identifier,
                "delta_sequence": progress.next_delta_sequence,
                "encoding": delta_encoding,
                "text": delta_text,
            },
            {
                RECORD_TYPE_METADATA_KEY: SNAPSHOT_DELTA_RECORD_TYPE,
                SNAPSHOT_ID_METADATA_KEY: progress.snapshot_identifier,
            },
        )
        progress.baseline_document = document
        progress.next_delta_sequence += 1
        progress.delta_character_count += len(delta_text)

    def save_procedure_metadata(self, procedure_id: str, metadata: ProcedureMetadata) -> None:
        self._persist_document(
            session_identifier_for_procedure(procedure_id), encode_procedure_metadata(metadata)
        )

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
        session_identifier = session_identifier_for_procedure(procedure_id)
        if session_identifier not in self._progress_by_session:
            self._refresh_progress(session_identifier)
        encoded_state = encode_procedure_metadata(
            ProcedureMetadata(procedure_id=procedure_id, state={key: value})
        )["state"]
        progress = self._progress_by_session.get(session_identifier)
        if progress is None:
            self.save_procedure_metadata(
                procedure_id, ProcedureMetadata(procedure_id=procedure_id, state={key: value})
            )
            return
        baseline_document = progress.baseline_document
        self._persist_document(
            session_identifier,
            {
                **baseline_document,
                "state": {**baseline_document.get("state", {}), **encoded_state},
            },
        )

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
