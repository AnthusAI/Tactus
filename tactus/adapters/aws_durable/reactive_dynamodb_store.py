"""A DynamoDB implementation of the reactive durable store, over an injected table object.

The table object is anything shaped like a boto3 DynamoDB `Table` resource, so tests need no
AWS. Every record lives in one table under the partition key `inbox_id` and the sort key
`record_key`. Floating-point numbers are stored as text because the DynamoDB document
serializer refuses floats.

Record keys:
  event#<sequence>                      one waiting event (JSON text in `event_json`)
  dedupe#<key>                          marks a dedupe key as seen; holds the winning sequence
  archive#<sequence>                    one archived event; records beyond capacity are deleted
  wake#current                          the idle execution's registered callback
  cursor#<timer name>                   a timer's last_fired cursor
  control#stop                          present when a stop was requested
  policy_history#carried                policy events kept for the inbox's next execution
  outbound#<channel>#<sequence>         one queued outbound message
  outbound_id#<message id>              marks an outbound id as seen
  outbound_last#<channel>               last dispatch time of a channel
  outbound_archive#<sequence>           settled outbound messages, bounded
  counter#<name>                        monotonic sequence counters
"""

import json
import logging
import time
from typing import Any, Callable, Iterator, Optional

from tactus.adapters.aws_durable.reactive_store import StoredInboxEvent, WakeCallbackRecord
from tactus.adapters.tenant_scope import resolve_tenant_scope, scoped_partition_prefix
from tactus.reactive.event_inbox import (
    ARCHIVED_AT_FIELD_NAME,
    DEFAULT_ARCHIVED_EVENT_CAPACITY,
    iso_text_from_epoch_seconds,
)
from tactus.reactive.event_outbox import (
    DEFAULT_ARCHIVED_MESSAGE_CAPACITY,
    validate_outbound_message,
)

logger = logging.getLogger(__name__)

PARTITION_KEY_ATTRIBUTE_NAME = "inbox_id"
SORT_KEY_ATTRIBUTE_NAME = "record_key"
TIME_TO_LIVE_ATTRIBUTE_NAME = "expires_at"
SEQUENCE_DIGITS = 20
QUERY_PAGE_SIZE = 25
DEFAULT_MARKER_RETENTION_SECONDS = 30 * 24 * 3600
DEFAULT_ORPHAN_GRACE_SECONDS = 300
CONDITIONAL_CHECK_FAILED_CODE = "ConditionalCheckFailedException"


def sequence_text(sequence: int) -> str:
    return f"{sequence:0{SEQUENCE_DIGITS}d}"


def is_conditional_check_failure(error: Exception) -> bool:
    error_response = getattr(error, "response", None)
    if not isinstance(error_response, dict):
        return False
    return error_response.get("Error", {}).get("Code") == CONDITIONAL_CHECK_FAILED_CODE


class DynamoDbReactiveStore:
    """Inbox and outbox store backed by one DynamoDB table.

    Putting an event writes the event record first and the dedupe marker second, because the
    marker is the commit point. An event whose marker names a different sequence, or that
    never got a marker within `orphan_grace_seconds`, is the leftover of a crashed put and is
    deleted instead of delivered. Ordering is by a monotonic sequence counter.
    """

    def __init__(
        self,
        table: Any,
        inbox_id: str,
        archived_event_capacity: int = DEFAULT_ARCHIVED_EVENT_CAPACITY,
        archived_message_capacity: int = DEFAULT_ARCHIVED_MESSAGE_CAPACITY,
        marker_retention_seconds: int = DEFAULT_MARKER_RETENTION_SECONDS,
        orphan_grace_seconds: float = DEFAULT_ORPHAN_GRACE_SECONDS,
        clock: Callable[[], float] = time.time,
        tenant_scope: Optional[str] = None,
        require_tenant_scope: bool = False,
    ):
        self._table = table
        resolved_scope = resolve_tenant_scope(
            tenant_scope, "DynamoDbReactiveStore", require_tenant_scope
        )
        if resolved_scope is not None:
            inbox_id = f"{scoped_partition_prefix(resolved_scope, 'inbox')}{inbox_id}"
        self._inbox_id = inbox_id
        self._archived_event_capacity = archived_event_capacity
        self._archived_message_capacity = archived_message_capacity
        self._marker_retention_seconds = marker_retention_seconds
        self._orphan_grace_seconds = orphan_grace_seconds
        self._clock = clock

    def put_event(self, event: dict[str, Any], dedupe_key: Optional[str]) -> bool:
        sequence = self._next_counter_value("event")
        event_record_key = f"event#{sequence_text(sequence)}"
        event_item = {
            "event_json": json.dumps(event, default=str),
            "stored_at": repr(self._clock()),
        }
        if dedupe_key is not None:
            event_item["dedupe_key"] = dedupe_key
        self._put(event_record_key, event_item)
        if dedupe_key is None:
            return True
        if self._put_marker_unless_present(f"dedupe#{dedupe_key}", sequence):
            return True
        self._delete(event_record_key)
        return False

    def claim_next_event(self) -> Optional[StoredInboxEvent]:
        for event_item in self._iterate_items("event#"):
            sequence = int(event_item[SORT_KEY_ATTRIBUTE_NAME].split("#", 1)[1])
            if self._is_deliverable(event_item, "dedupe#", sequence):
                return StoredInboxEvent(sequence, json.loads(event_item["event_json"]))
        return None

    def mark_event_done(self, sequence: int) -> None:
        self._delete(f"event#{sequence_text(sequence)}")

    def pending_event_count(self) -> int:
        return self._count_items("event#")

    def archive_event(
        self, archived_event: dict[str, Any], archived_at_epoch_seconds: float
    ) -> None:
        stamped_event = dict(archived_event)
        stamped_event[ARCHIVED_AT_FIELD_NAME] = iso_text_from_epoch_seconds(
            archived_at_epoch_seconds
        )
        sequence = self._next_counter_value("archive")
        self._put(
            f"archive#{sequence_text(sequence)}",
            {
                "event_json": json.dumps(stamped_event, default=str),
                "archived_at": repr(archived_at_epoch_seconds),
            },
        )
        expired_sequence = sequence - self._archived_event_capacity
        if expired_sequence > 0:
            self._delete(f"archive#{sequence_text(expired_sequence)}")

    def archived_events(
        self, since_epoch_seconds: Optional[float], source: Optional[str]
    ) -> list[dict[str, Any]]:
        matching_events = []
        for archive_item in self._query_items("archive#"):
            archived_at = float(archive_item["archived_at"])
            archived_event = json.loads(archive_item["event_json"])
            if since_epoch_seconds is not None and archived_at <= since_epoch_seconds:
                continue
            if source is not None and archived_event.get("source") != source:
                continue
            matching_events.append(archived_event)
        return matching_events

    def register_wake_callback(self, record: WakeCallbackRecord) -> None:
        self._put("wake#current", {"record_json": json.dumps(record.to_dict())})

    def read_wake_callback(self) -> Optional[WakeCallbackRecord]:
        item = self._get("wake#current")
        if item is None:
            return None
        return WakeCallbackRecord.from_dict(json.loads(item["record_json"]))

    def clear_wake_callback(self, callback_id: str) -> None:
        current_record = self.read_wake_callback()
        if current_record is None or current_record.callback_id != callback_id:
            return
        try:
            self._table.delete_item(
                Key=self._key("wake#current"),
                ConditionExpression="record_json = :expected_record_json",
                ExpressionAttributeValues={
                    ":expected_record_json": json.dumps(current_record.to_dict())
                },
            )
        except Exception as delete_error:
            if not is_conditional_check_failure(delete_error):
                raise

    def save_timer_cursor(self, timer_name: str, cursor: dict[str, float]) -> None:
        self._put(f"cursor#{timer_name}", {"cursor_json": json.dumps(cursor)})

    def load_timer_cursor(self, timer_name: str) -> Optional[dict[str, float]]:
        item = self._get(f"cursor#{timer_name}")
        return None if item is None else json.loads(item["cursor_json"])

    def request_stop(self) -> None:
        self._put("control#stop", {"requested_at": repr(self._clock())})

    def clear_stop_request(self) -> None:
        self._delete("control#stop")

    def is_stop_requested(self) -> bool:
        return self._get("control#stop") is not None

    def load_carried_policy_history(self) -> list[dict[str, Any]]:
        carried_item = self._get("policy_history#carried")
        if carried_item is None:
            return []
        return list(json.loads(carried_item["records_json"]))

    def save_carried_policy_history(self, policy_records: list[dict[str, Any]]) -> None:
        self._put(
            "policy_history#carried",
            {
                "records_json": json.dumps(policy_records, default=str),
                "saved_at": repr(self._clock()),
            },
        )

    def enqueue_outbound(self, message: dict[str, Any]) -> bool:
        well_formed_message = validate_outbound_message(message)
        channel = well_formed_message["channel"]
        if "#" in channel:
            raise ValueError("A channel stored in DynamoDB must not contain '#'")
        sequence = self._next_counter_value("outbound")
        queue_record_key = f"outbound#{channel}#{sequence_text(sequence)}"
        self._put(
            queue_record_key,
            {
                "message_json": json.dumps(well_formed_message, default=str),
                "message_id": well_formed_message["id"],
                "stored_at": repr(self._clock()),
            },
        )
        if self._put_marker_unless_present(f"outbound_id#{well_formed_message['id']}", sequence):
            return True
        self._delete(queue_record_key)
        return False

    def outbound_channels_with_queued_messages(self) -> list[str]:
        channels: list[str] = []
        for queue_item in self._query_items("outbound#"):
            channel = queue_item[SORT_KEY_ATTRIBUTE_NAME].split("#")[1]
            if channel not in channels:
                channels.append(channel)
        return channels

    def outbound_head_of_channel(self, channel: str) -> Optional[dict[str, Any]]:
        head_item = self._head_outbound_item(channel)
        return None if head_item is None else json.loads(head_item["message_json"])

    def settle_outbound(self, message: dict[str, Any], settled_entry: dict[str, Any]) -> None:
        channel = message["channel"]
        head_item = self._head_outbound_item(channel)
        if head_item is not None and head_item["message_id"] == message["id"]:
            self._delete(head_item[SORT_KEY_ATTRIBUTE_NAME])
        if settled_entry.get("status") == "dispatched":
            self._put(
                f"outbound_last#{channel}",
                {"dispatched_at": repr(float(settled_entry["settled_at_epoch_seconds"]))},
            )
        sequence = self._next_counter_value("outbound_archive")
        self._put(
            f"outbound_archive#{sequence_text(sequence)}",
            {"entry_json": json.dumps(settled_entry, default=str)},
        )
        expired_sequence = sequence - self._archived_message_capacity
        if expired_sequence > 0:
            self._delete(f"outbound_archive#{sequence_text(expired_sequence)}")

    def last_outbound_dispatch_time(self, channel: str) -> Optional[float]:
        item = self._get(f"outbound_last#{channel}")
        return None if item is None else float(item["dispatched_at"])

    def queued_outbound_count(self) -> int:
        return self._count_items("outbound#")

    def archived_outbound(self) -> list[dict[str, Any]]:
        return [json.loads(item["entry_json"]) for item in self._query_items("outbound_archive#")]

    def _head_outbound_item(self, channel: str) -> Optional[dict[str, Any]]:
        for queue_item in self._iterate_items(f"outbound#{channel}#"):
            sequence = int(queue_item[SORT_KEY_ATTRIBUTE_NAME].rsplit("#", 1)[1])
            if self._is_deliverable(queue_item, "outbound_id#", sequence):
                return queue_item
        return None

    def _is_deliverable(self, item: dict[str, Any], marker_prefix: str, sequence: int) -> bool:
        marker_name = item.get("dedupe_key") or item.get("message_id")
        if marker_name is None:
            return True
        marker_item = self._get(f"{marker_prefix}{marker_name}")
        if marker_item is not None:
            if int(marker_item["sequence"]) == sequence:
                return True
            self._delete(item[SORT_KEY_ATTRIBUTE_NAME])
            return False
        stored_for_seconds = self._clock() - float(item.get("stored_at", "0"))
        if stored_for_seconds > self._orphan_grace_seconds:
            logger.warning("Deleting orphaned store record %s", item[SORT_KEY_ATTRIBUTE_NAME])
            self._delete(item[SORT_KEY_ATTRIBUTE_NAME])
        return False

    def _put_marker_unless_present(self, marker_record_key: str, sequence: int) -> bool:
        try:
            self._table.put_item(
                Item={
                    **self._key(marker_record_key),
                    "sequence": sequence,
                    TIME_TO_LIVE_ATTRIBUTE_NAME: int(self._clock())
                    + self._marker_retention_seconds,
                },
                ConditionExpression="attribute_not_exists(record_key)",
            )
        except Exception as put_error:
            if is_conditional_check_failure(put_error):
                return False
            raise
        return True

    def _next_counter_value(self, counter_name: str) -> int:
        response = self._table.update_item(
            Key=self._key(f"counter#{counter_name}"),
            UpdateExpression="ADD counter_value :increment",
            ExpressionAttributeValues={":increment": 1},
            ReturnValues="UPDATED_NEW",
        )
        return int(response["Attributes"]["counter_value"])

    def _key(self, record_key: str) -> dict[str, str]:
        return {PARTITION_KEY_ATTRIBUTE_NAME: self._inbox_id, SORT_KEY_ATTRIBUTE_NAME: record_key}

    def _put(self, record_key: str, attributes: dict[str, Any]) -> None:
        self._table.put_item(Item={**self._key(record_key), **attributes})

    def _get(self, record_key: str) -> Optional[dict[str, Any]]:
        return self._table.get_item(Key=self._key(record_key), ConsistentRead=True).get("Item")

    def _delete(self, record_key: str) -> None:
        self._table.delete_item(Key=self._key(record_key))

    def _query_arguments(self, prefix: str) -> dict[str, Any]:
        return {
            "KeyConditionExpression": "inbox_id = :inbox_id AND begins_with(record_key, :prefix)",
            "ExpressionAttributeValues": {":inbox_id": self._inbox_id, ":prefix": prefix},
            "ConsistentRead": True,
        }

    def _iterate_items(
        self, prefix: str, page_size: int = QUERY_PAGE_SIZE
    ) -> Iterator[dict[str, Any]]:
        query_arguments = {**self._query_arguments(prefix), "Limit": page_size}
        while True:
            response = self._table.query(**query_arguments)
            yield from response.get("Items", [])
            last_evaluated_key = response.get("LastEvaluatedKey")
            if not last_evaluated_key:
                return
            query_arguments["ExclusiveStartKey"] = last_evaluated_key

    def _query_items(self, prefix: str) -> list[dict[str, Any]]:
        return list(self._iterate_items(prefix))

    def _count_items(self, prefix: str) -> int:
        total_count = 0
        query_arguments = {**self._query_arguments(prefix), "Select": "COUNT"}
        while True:
            response = self._table.query(**query_arguments)
            total_count += int(response.get("Count", 0))
            last_evaluated_key = response.get("LastEvaluatedKey")
            if not last_evaluated_key:
                return total_count
            query_arguments["ExclusiveStartKey"] = last_evaluated_key
