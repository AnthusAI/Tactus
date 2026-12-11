"""The external durable store a reactive durable execution reads its events from.

A durable function can be replayed from the top at any time, so nothing the reactive
procedure needs between events may live in process memory. The store is the source of
truth for what remains to be done: events waiting for a handler, the archive, timer
cursors, outbound messages, a stop flag, and the single wake-up callback the front door
uses to rouse an idle execution.
"""

import collections
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional, Protocol

from tactus.reactive.event_inbox import (
    ARCHIVED_AT_FIELD_NAME,
    DEFAULT_ARCHIVED_EVENT_CAPACITY,
    DEFAULT_DEDUPE_MEMORY_CAPACITY,
    iso_text_from_epoch_seconds,
)
from tactus.reactive.event_outbox import (
    DEFAULT_ARCHIVED_MESSAGE_CAPACITY,
    DEFAULT_MESSAGE_ID_MEMORY_CAPACITY,
    validate_outbound_message,
)


@dataclass(frozen=True)
class StoredInboxEvent:
    """An event as the store holds it, with the sequence number that orders it."""

    sequence: int
    event: dict[str, Any]


@dataclass(frozen=True)
class WakeCallbackRecord:
    """The idle execution's currently registered callback, as the forwarder reads it.

    A callback id is registered for exactly one idle wait and is never reused.
    """

    callback_id: str
    registered_at_epoch_seconds: float
    wake_deadline_epoch_seconds: Optional[float]

    def to_dict(self) -> dict[str, Any]:
        return {
            "callback_id": self.callback_id,
            "registered_at_epoch_seconds": self.registered_at_epoch_seconds,
            "wake_deadline_epoch_seconds": self.wake_deadline_epoch_seconds,
        }

    @classmethod
    def from_dict(cls, record: dict[str, Any]) -> "WakeCallbackRecord":
        deadline = record.get("wake_deadline_epoch_seconds")
        return cls(
            callback_id=str(record["callback_id"]),
            registered_at_epoch_seconds=float(record["registered_at_epoch_seconds"]),
            wake_deadline_epoch_seconds=None if deadline is None else float(deadline),
        )


class DurableInboxStore(Protocol):
    """Inbox side of the store: events, archive, timer cursors, wake-up callback, stop flag."""

    def put_event(self, event: dict[str, Any], dedupe_key: Optional[str]) -> bool:
        """Store an event unless its dedupe key was already stored. False means a duplicate."""
        ...

    def claim_next_event(self) -> Optional[StoredInboxEvent]:
        """The oldest event that is not done. Claiming an already claimed event returns it again."""
        ...

    def mark_event_done(self, sequence: int) -> None: ...

    def pending_event_count(self) -> int: ...

    def archive_event(
        self, archived_event: dict[str, Any], archived_at_epoch_seconds: float
    ) -> None:
        """Keep an unmatched event in the bounded archive, dropping the oldest beyond capacity."""
        ...

    def archived_events(
        self, since_epoch_seconds: Optional[float], source: Optional[str]
    ) -> list[dict[str, Any]]: ...

    def register_wake_callback(self, record: WakeCallbackRecord) -> None: ...

    def read_wake_callback(self) -> Optional[WakeCallbackRecord]: ...

    def clear_wake_callback(self, callback_id: str) -> None: ...

    def save_timer_cursor(self, timer_name: str, cursor: dict[str, float]) -> None: ...

    def load_timer_cursor(self, timer_name: str) -> Optional[dict[str, float]]: ...

    def request_stop(self) -> None: ...

    def clear_stop_request(self) -> None:
        """Forget a stop request so that a new execution can run on this inbox."""
        ...

    def is_stop_requested(self) -> bool: ...

    def load_carried_policy_history(self) -> list[dict[str, Any]]:
        """Policy events an earlier execution on this inbox saved for the next one."""
        ...

    def save_carried_policy_history(self, policy_records: list[dict[str, Any]]) -> None:
        """Replace the saved policy events with these (the whole list, oldest first)."""
        ...


class DurableOutboxStore(Protocol):
    """Outbound side of the store: per-channel queues, pacing times and a bounded archive."""

    def enqueue_outbound(self, message: dict[str, Any]) -> bool:
        """Queue a message unless its id was already queued. False means a duplicate."""
        ...

    def outbound_channels_with_queued_messages(self) -> list[str]: ...

    def outbound_head_of_channel(self, channel: str) -> Optional[dict[str, Any]]: ...

    def settle_outbound(self, message: dict[str, Any], settled_entry: dict[str, Any]) -> None:
        """Remove the head message of its channel and archive the settled entry."""
        ...

    def last_outbound_dispatch_time(self, channel: str) -> Optional[float]: ...

    def queued_outbound_count(self) -> int: ...

    def archived_outbound(self) -> list[dict[str, Any]]: ...


class InMemoryReactiveStore:
    """Thread-safe in-memory implementation of both store interfaces, for tests and local runs.

    `clock` stamps registration times. Each function in `wake_registration_listeners` is called
    with the record right after a wake-up callback is registered, which lets a test act at the
    moment an execution becomes idle.
    """

    def __init__(
        self,
        archived_event_capacity: int = DEFAULT_ARCHIVED_EVENT_CAPACITY,
        dedupe_memory_capacity: int = DEFAULT_DEDUPE_MEMORY_CAPACITY,
        archived_message_capacity: int = DEFAULT_ARCHIVED_MESSAGE_CAPACITY,
        message_id_memory_capacity: int = DEFAULT_MESSAGE_ID_MEMORY_CAPACITY,
        clock: Callable[[], float] = time.time,
    ):
        self._lock = threading.RLock()
        self._clock = clock
        self._events: dict[int, dict[str, Any]] = {}
        self._next_event_sequence = 1
        self._seen_dedupe_keys: collections.OrderedDict[str, None] = collections.OrderedDict()
        self._dedupe_memory_capacity = dedupe_memory_capacity
        self._archived_entries: collections.deque[tuple[float, dict[str, Any]]] = collections.deque(
            maxlen=archived_event_capacity
        )
        self._wake_callback: Optional[WakeCallbackRecord] = None
        self._timer_cursors: dict[str, dict[str, float]] = {}
        self._stop_requested = False
        self._outbound_queues: dict[str, collections.deque[dict[str, Any]]] = {}
        self._seen_message_ids: collections.OrderedDict[str, None] = collections.OrderedDict()
        self._message_id_memory_capacity = message_id_memory_capacity
        self._last_dispatch_by_channel: dict[str, float] = {}
        self._archived_messages: collections.deque[dict[str, Any]] = collections.deque(
            maxlen=archived_message_capacity
        )
        self._carried_policy_history: list[dict[str, Any]] = []
        self.wake_registration_listeners: list[Callable[[WakeCallbackRecord], None]] = []
        self.claim_count = 0

    def put_event(self, event: dict[str, Any], dedupe_key: Optional[str]) -> bool:
        with self._lock:
            if dedupe_key is not None:
                if dedupe_key in self._seen_dedupe_keys:
                    return False
                self._seen_dedupe_keys[dedupe_key] = None
                while len(self._seen_dedupe_keys) > self._dedupe_memory_capacity:
                    self._seen_dedupe_keys.popitem(last=False)
            self._events[self._next_event_sequence] = dict(event)
            self._next_event_sequence += 1
        return True

    def claim_next_event(self) -> Optional[StoredInboxEvent]:
        with self._lock:
            self.claim_count += 1
            if not self._events:
                return None
            oldest_sequence = min(self._events)
            return StoredInboxEvent(oldest_sequence, dict(self._events[oldest_sequence]))

    def mark_event_done(self, sequence: int) -> None:
        with self._lock:
            self._events.pop(sequence, None)

    def pending_event_count(self) -> int:
        with self._lock:
            return len(self._events)

    def archive_event(
        self, archived_event: dict[str, Any], archived_at_epoch_seconds: float
    ) -> None:
        stamped_event = dict(archived_event)
        stamped_event[ARCHIVED_AT_FIELD_NAME] = iso_text_from_epoch_seconds(
            archived_at_epoch_seconds
        )
        with self._lock:
            self._archived_entries.append((archived_at_epoch_seconds, stamped_event))

    def archived_events(
        self, since_epoch_seconds: Optional[float], source: Optional[str]
    ) -> list[dict[str, Any]]:
        with self._lock:
            return [
                dict(archived_event)
                for archived_at, archived_event in self._archived_entries
                if (since_epoch_seconds is None or archived_at > since_epoch_seconds)
                and (source is None or archived_event.get("source") == source)
            ]

    def register_wake_callback(self, record: WakeCallbackRecord) -> None:
        with self._lock:
            self._wake_callback = record
            listeners = list(self.wake_registration_listeners)
        for listener in listeners:
            listener(record)

    def read_wake_callback(self) -> Optional[WakeCallbackRecord]:
        with self._lock:
            return self._wake_callback

    def clear_wake_callback(self, callback_id: str) -> None:
        with self._lock:
            if self._wake_callback is not None and self._wake_callback.callback_id == callback_id:
                self._wake_callback = None

    def save_timer_cursor(self, timer_name: str, cursor: dict[str, float]) -> None:
        with self._lock:
            self._timer_cursors[timer_name] = dict(cursor)

    def load_timer_cursor(self, timer_name: str) -> Optional[dict[str, float]]:
        with self._lock:
            cursor = self._timer_cursors.get(timer_name)
            return dict(cursor) if cursor is not None else None

    def request_stop(self) -> None:
        with self._lock:
            self._stop_requested = True

    def clear_stop_request(self) -> None:
        with self._lock:
            self._stop_requested = False

    def is_stop_requested(self) -> bool:
        with self._lock:
            return self._stop_requested

    def load_carried_policy_history(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(record) for record in self._carried_policy_history]

    def save_carried_policy_history(self, policy_records: list[dict[str, Any]]) -> None:
        with self._lock:
            self._carried_policy_history = [dict(record) for record in policy_records]

    def enqueue_outbound(self, message: dict[str, Any]) -> bool:
        well_formed_message = validate_outbound_message(message)
        with self._lock:
            if well_formed_message["id"] in self._seen_message_ids:
                return False
            self._seen_message_ids[well_formed_message["id"]] = None
            while len(self._seen_message_ids) > self._message_id_memory_capacity:
                self._seen_message_ids.popitem(last=False)
            self._outbound_queues.setdefault(
                well_formed_message["channel"], collections.deque()
            ).append(well_formed_message)
        return True

    def outbound_channels_with_queued_messages(self) -> list[str]:
        with self._lock:
            return [channel for channel, queue in self._outbound_queues.items() if queue]

    def outbound_head_of_channel(self, channel: str) -> Optional[dict[str, Any]]:
        with self._lock:
            channel_queue = self._outbound_queues.get(channel)
            return dict(channel_queue[0]) if channel_queue else None

    def settle_outbound(self, message: dict[str, Any], settled_entry: dict[str, Any]) -> None:
        with self._lock:
            channel_queue = self._outbound_queues.get(message["channel"])
            if channel_queue and channel_queue[0]["id"] == message["id"]:
                channel_queue.popleft()
            if settled_entry.get("status") == "dispatched":
                self._last_dispatch_by_channel[message["channel"]] = float(
                    settled_entry["settled_at_epoch_seconds"]
                )
            self._archived_messages.append(dict(settled_entry))

    def last_outbound_dispatch_time(self, channel: str) -> Optional[float]:
        with self._lock:
            return self._last_dispatch_by_channel.get(channel)

    def queued_outbound_count(self) -> int:
        with self._lock:
            return sum(len(queue) for queue in self._outbound_queues.values())

    def archived_outbound(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(entry) for entry in self._archived_messages]
