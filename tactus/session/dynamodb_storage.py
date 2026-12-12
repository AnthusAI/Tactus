"""Procedure storage in one DynamoDB table, so short runs on Lambda share a session.

The table is anything shaped like a boto3 DynamoDB `Table` resource. Every session uses
the partition key `inbox_id` with the value `session#<procedure id>`, or `tenant#<scope>#session#<procedure id>` when the host
supplies a tenant scope (see docs/AGENTCORE.md, multi-tenant deployments), and these sort keys:
  metadata   the run metadata as JSON text: state, saved conversation history, checkpoints
  policy     the policy history as JSON text
The partition key and sort key names match the reactive store, so one table serves both.
A single item holds at most 400 KB, so keep `saved_history_message_limit` modest.
"""

import json
from typing import Any, Callable, Dict, List, Optional

from tactus.adapters.memory import MemoryStorage
from tactus.adapters.storage_identifiers import validate_storage_identifier
from tactus.adapters.tenant_scope import resolve_tenant_scope, scoped_partition_prefix
from tactus.adapters.metadata_codec import decode_procedure_metadata, encode_procedure_metadata
from tactus.protocols.models import ProcedureMetadata

PARTITION_KEY_ATTRIBUTE_NAME = "inbox_id"
SORT_KEY_ATTRIBUTE_NAME = "record_key"
METADATA_SORT_KEY = "metadata"
POLICY_SORT_KEY = "policy"
DOCUMENT_ATTRIBUTE_NAME = "document_json"


class DynamoDbSessionStorage(MemoryStorage):
    """Loads a session's records at first use and writes them back whenever they change."""

    def __init__(
        self,
        table: Any,
        *,
        tenant_scope: Optional[str] = None,
        require_tenant_scope: bool = False,
    ):
        super().__init__()
        self._table = table
        self._tenant_scope = resolve_tenant_scope(
            tenant_scope, "DynamoDbSessionStorage", require_tenant_scope
        )
        self._partition_prefix = scoped_partition_prefix(self._tenant_scope, "session")

    def _key(self, procedure_id: str, sort_key: str) -> Dict[str, str]:
        validate_storage_identifier(procedure_id, "session id")
        return {
            PARTITION_KEY_ATTRIBUTE_NAME: f"{self._partition_prefix}{procedure_id}",
            SORT_KEY_ATTRIBUTE_NAME: sort_key,
        }

    def _read_document(self, procedure_id: str, sort_key: str) -> Any:
        response = self._table.get_item(Key=self._key(procedure_id, sort_key), ConsistentRead=True)
        item = response.get("Item")
        return json.loads(item[DOCUMENT_ATTRIBUTE_NAME]) if item else None

    def _write_document(self, procedure_id: str, sort_key: str, document: Any) -> None:
        item = self._key(procedure_id, sort_key)
        item[DOCUMENT_ATTRIBUTE_NAME] = json.dumps(document)
        self._table.put_item(Item=item)

    def load_procedure_metadata(self, procedure_id: str) -> ProcedureMetadata:
        if procedure_id not in self._procedures:
            document = self._read_document(procedure_id, METADATA_SORT_KEY)
            if document is not None:
                self._procedures[procedure_id] = decode_procedure_metadata(document)
        return super().load_procedure_metadata(procedure_id)

    def save_procedure_metadata(self, procedure_id: str, metadata: ProcedureMetadata) -> None:
        super().save_procedure_metadata(procedure_id, metadata)
        self._write_document(procedure_id, METADATA_SORT_KEY, encode_procedure_metadata(metadata))

    def _load_policy_history(self, procedure_id: str) -> None:
        if procedure_id not in self._policy_events_by_procedure_id:
            self._policy_events_by_procedure_id[procedure_id] = (
                self._read_document(procedure_id, POLICY_SORT_KEY) or []
            )

    def _save_policy_history(self, procedure_id: str) -> None:
        self._write_document(
            procedure_id, POLICY_SORT_KEY, self._policy_events_by_procedure_id[procedure_id]
        )

    def append_policy_event(self, procedure_id: str, policy_event: Dict[str, Any]) -> None:
        self._load_policy_history(procedure_id)
        super().append_policy_event(procedure_id, policy_event)
        self._save_policy_history(procedure_id)

    def compact_policy_events(
        self, procedure_id: str, keep_policy_event: Callable[[Dict[str, Any]], bool]
    ) -> int:
        self._load_policy_history(procedure_id)
        removed_count = super().compact_policy_events(procedure_id, keep_policy_event)
        if removed_count:
            self._save_policy_history(procedure_id)
        return removed_count

    def load_policy_events(self, procedure_id: str) -> List[Dict[str, Any]]:
        self._load_policy_history(procedure_id)
        return super().load_policy_events(procedure_id)
