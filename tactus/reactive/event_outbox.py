"""The queue of outbound messages a reactive procedure has asked to send."""

import collections
import threading
from typing import Any, Optional, Protocol

from tactus.reactive.event_inbox import iso_text_from_epoch_seconds

DEFAULT_ARCHIVED_MESSAGE_CAPACITY = 1000
DEFAULT_MESSAGE_ID_MEMORY_CAPACITY = 10000
REQUIRED_MESSAGE_FIELD_NAMES = ("channel", "id", "to", "body")


class EventOutbox(Protocol):
    """What the outbox dispatcher needs from message storage, whatever the transport."""

    def enqueue(self, message: dict[str, Any]) -> bool: ...

    def channels_with_queued_messages(self) -> list[str]: ...

    def head_of_channel(self, channel: str) -> Optional[dict[str, Any]]: ...

    def record_dispatched(self, message: dict[str, Any], dispatched_at: float) -> None: ...

    def record_denied(
        self,
        message: dict[str, Any],
        denying_rule_id: Optional[str],
        denial_reason: Optional[str],
        denied_at: float,
    ) -> None: ...

    def last_dispatch_time(self, channel: str) -> Optional[float]: ...

    def queued_message_count(self) -> int: ...

    def archived(self) -> list[dict[str, Any]]: ...

    def close(self) -> None: ...


def validate_outbound_message(message: Any) -> dict[str, Any]:
    """Return a copy of a well-formed outbound message or raise ValueError."""
    if not isinstance(message, dict):
        raise ValueError("Outbox.send requires a table with channel, id, to and body")
    for required_field_name in REQUIRED_MESSAGE_FIELD_NAMES:
        if message.get(required_field_name) in (None, ""):
            raise ValueError(f"Outbox.send requires '{required_field_name}'")
    for text_field_name in ("channel", "id"):
        if not isinstance(message[text_field_name], str):
            raise ValueError(f"Outbox.send '{text_field_name}' must be a string")
    return dict(message)


class MemoryOutbox:
    """Thread-safe per-channel first-in-first-out queues with a bounded archive.

    Persistence goes through the journal hooks, which are empty here and filled in
    by the file-backed subclass.
    """

    def __init__(
        self,
        archived_message_capacity: int = DEFAULT_ARCHIVED_MESSAGE_CAPACITY,
        message_id_memory_capacity: int = DEFAULT_MESSAGE_ID_MEMORY_CAPACITY,
    ):
        self._queues_by_channel: dict[str, collections.deque[dict[str, Any]]] = {}
        self._archived_messages: collections.deque[dict[str, Any]] = collections.deque(
            maxlen=archived_message_capacity
        )
        self._seen_message_ids: collections.OrderedDict[str, None] = collections.OrderedDict()
        self._message_id_memory_capacity = message_id_memory_capacity
        self._last_dispatched_at_by_channel: dict[str, float] = {}
        self._lock = threading.RLock()

    def enqueue(self, message: dict[str, Any]) -> bool:
        well_formed_message = validate_outbound_message(message)
        with self._lock:
            if well_formed_message["id"] in self._seen_message_ids:
                return False
            self._remember_message_id(well_formed_message["id"])
            channel_queue = self._queues_by_channel.setdefault(
                well_formed_message["channel"], collections.deque()
            )
            channel_queue.append(well_formed_message)
            self._journal_enqueue(well_formed_message)
        return True

    def channels_with_queued_messages(self) -> list[str]:
        with self._lock:
            return [channel for channel, queue in self._queues_by_channel.items() if queue]

    def head_of_channel(self, channel: str) -> Optional[dict[str, Any]]:
        with self._lock:
            channel_queue = self._queues_by_channel.get(channel)
            return channel_queue[0] if channel_queue else None

    def record_dispatched(self, message: dict[str, Any], dispatched_at: float) -> None:
        with self._lock:
            self._remove_from_queue(message)
            self._last_dispatched_at_by_channel[message["channel"]] = dispatched_at
            archived_entry = {
                **message,
                "status": "dispatched",
                "settled_at": iso_text_from_epoch_seconds(dispatched_at),
                "settled_at_epoch_seconds": dispatched_at,
            }
            self._archived_messages.append(archived_entry)
            self._journal_settled(archived_entry)

    def record_denied(
        self,
        message: dict[str, Any],
        denying_rule_id: Optional[str],
        denial_reason: Optional[str],
        denied_at: float,
    ) -> None:
        with self._lock:
            self._remove_from_queue(message)
            archived_entry = {
                **message,
                "status": "denied",
                "denying_rule_id": denying_rule_id,
                "denial_reason": denial_reason,
                "settled_at": iso_text_from_epoch_seconds(denied_at),
                "settled_at_epoch_seconds": denied_at,
            }
            self._archived_messages.append(archived_entry)
            self._journal_settled(archived_entry)

    def last_dispatch_time(self, channel: str) -> Optional[float]:
        with self._lock:
            return self._last_dispatched_at_by_channel.get(channel)

    def queued_message_count(self) -> int:
        with self._lock:
            return sum(len(queue) for queue in self._queues_by_channel.values())

    def archived(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._archived_messages)

    def close(self) -> None:
        self._release_journal()

    def _remove_from_queue(self, message: dict[str, Any]) -> None:
        channel_queue = self._queues_by_channel.get(message["channel"])
        if channel_queue and channel_queue[0]["id"] == message["id"]:
            channel_queue.popleft()

    def _remember_message_id(self, message_id: str) -> None:
        self._seen_message_ids[message_id] = None
        while len(self._seen_message_ids) > self._message_id_memory_capacity:
            self._seen_message_ids.popitem(last=False)

    def _journal_enqueue(self, message: dict[str, Any]) -> None:
        return None

    def _journal_settled(self, archived_entry: dict[str, Any]) -> None:
        return None

    def _release_journal(self) -> None:
        return None


InMemoryEventOutbox = MemoryOutbox
