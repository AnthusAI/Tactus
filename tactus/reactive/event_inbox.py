"""The queue a reactive procedure reads events from."""

import collections
import datetime
import threading
import time
from typing import Any, Callable, Optional, Protocol, Union

DEFAULT_ARCHIVED_EVENT_CAPACITY = 1000
DEFAULT_DEDUPE_MEMORY_CAPACITY = 10000
ARCHIVED_AT_FIELD_NAME = "archived_at"

SinceValue = Union[None, int, float, str, datetime.datetime]


class EventInbox(Protocol):
    """What the reactive event loop needs from an inbox, whatever the transport."""

    def configure(
        self,
        dedupe_by: Optional[str] = None,
        archived_event_capacity: Optional[int] = None,
    ) -> None: ...

    def put(self, event: dict[str, Any]) -> bool: ...

    def next(self, timeout_seconds: Optional[float]) -> Optional[dict[str, Any]]: ...

    def done(self, event_or_sequence: Union[dict[str, Any], int]) -> None: ...

    def archive(self, event: dict[str, Any]) -> None: ...

    def archived(
        self, since: SinceValue = None, source: Optional[str] = None
    ) -> list[dict[str, Any]]: ...

    def wake(self) -> None: ...

    def pending_event_count(self) -> int: ...

    def close(self) -> None: ...

    def is_closed(self) -> bool: ...


def epoch_seconds_from_since_value(since: SinceValue) -> Optional[float]:
    """Accept epoch seconds, an ISO-8601 string or a datetime as a point in time."""
    if since is None:
        return None
    if isinstance(since, bool):
        raise ValueError(f"Not a point in time: {since!r}")
    if isinstance(since, (int, float)):
        return float(since)
    if isinstance(since, datetime.datetime):
        parsed_moment = since
    elif isinstance(since, str):
        parsed_moment = datetime.datetime.fromisoformat(since.replace("Z", "+00:00"))
    else:
        raise ValueError(f"Not a point in time: {since!r}")
    if parsed_moment.tzinfo is None:
        parsed_moment = parsed_moment.replace(tzinfo=datetime.timezone.utc)
    return parsed_moment.timestamp()


def iso_text_from_epoch_seconds(epoch_seconds: float) -> str:
    return datetime.datetime.fromtimestamp(epoch_seconds, datetime.timezone.utc).isoformat()


class MemoryInbox:
    """Thread-safe first-in-first-out inbox with deduplication and a bounded archive.

    Persistence goes through the journal hooks, which this class leaves empty and a
    file-backed subclass fills in. Time comes from an injectable clock so a later
    timer can wake `next` at a deadline without real sleeping in tests.
    """

    def __init__(
        self,
        archived_event_capacity: int = DEFAULT_ARCHIVED_EVENT_CAPACITY,
        dedupe_memory_capacity: int = DEFAULT_DEDUPE_MEMORY_CAPACITY,
        clock: Callable[[], float] = time.time,
        dedupe_by: Optional[str] = None,
    ):
        self._pending_events: collections.deque[tuple[int, dict[str, Any]]] = collections.deque()
        self._in_flight_events: dict[int, tuple[int, dict[str, Any]]] = {}
        self._archived_entries: collections.deque[tuple[float, dict[str, Any]]] = collections.deque(
            maxlen=archived_event_capacity
        )
        self._seen_dedupe_keys: collections.OrderedDict[str, None] = collections.OrderedDict()
        self._dedupe_memory_capacity = dedupe_memory_capacity
        self._dedupe_by = dedupe_by
        self._clock = clock
        self._next_sequence = 1
        self._condition = threading.Condition()
        self._closed = False

    def configure(
        self,
        dedupe_by: Optional[str] = None,
        archived_event_capacity: Optional[int] = None,
    ) -> None:
        with self._condition:
            self._dedupe_by = dedupe_by
            if archived_event_capacity is not None:
                self._archived_entries = collections.deque(
                    self._archived_entries, maxlen=archived_event_capacity
                )

    def put(self, event: dict[str, Any]) -> bool:
        if not isinstance(event, dict):
            raise TypeError("A reactive event must be a dict")
        with self._condition:
            if self._closed:
                return False
            dedupe_key = self._dedupe_key_for(event)
            if dedupe_key is not None and dedupe_key in self._seen_dedupe_keys:
                return False
            sequence = self._next_sequence
            self._next_sequence += 1
            if dedupe_key is not None:
                self._remember_dedupe_key(dedupe_key)
            self._journal_put(sequence, event, dedupe_key)
            self._pending_events.append((sequence, event))
            self._condition.notify_all()
        return True

    def next(self, timeout_seconds: Optional[float]) -> Optional[dict[str, Any]]:
        deadline = None if timeout_seconds is None else self._clock() + timeout_seconds
        with self._condition:
            while not self._pending_events and not self._closed:
                if deadline is None:
                    self._condition.wait()
                    continue
                remaining_seconds = deadline - self._clock()
                if remaining_seconds <= 0:
                    return None
                self._condition.wait(timeout=remaining_seconds)
            if not self._pending_events:
                return None
            sequence, event = self._pending_events.popleft()
            self._in_flight_events[id(event)] = (sequence, event)
            return event

    def done(self, event_or_sequence: Union[dict[str, Any], int]) -> None:
        with self._condition:
            if isinstance(event_or_sequence, dict):
                in_flight_entry = self._in_flight_events.pop(id(event_or_sequence), None)
                finished_sequence = in_flight_entry[0] if in_flight_entry else None
            else:
                finished_sequence = event_or_sequence
                for in_flight_key, (in_flight_sequence, _) in list(self._in_flight_events.items()):
                    if in_flight_sequence == finished_sequence:
                        del self._in_flight_events[in_flight_key]
            if finished_sequence is not None:
                self._journal_done(finished_sequence)

    def archive(self, event: dict[str, Any]) -> None:
        with self._condition:
            archived_at = self._clock()
            archived_event = dict(event)
            archived_event[ARCHIVED_AT_FIELD_NAME] = iso_text_from_epoch_seconds(archived_at)
            self._archived_entries.append((archived_at, archived_event))
            self._journal_archive(archived_at, archived_event)

    def archived(
        self, since: SinceValue = None, source: Optional[str] = None
    ) -> list[dict[str, Any]]:
        since_epoch_seconds = epoch_seconds_from_since_value(since)
        with self._condition:
            return [
                archived_event
                for archived_at, archived_event in self._archived_entries
                if (since_epoch_seconds is None or archived_at > since_epoch_seconds)
                and (source is None or archived_event.get("source") == source)
            ]

    def wake(self) -> None:
        with self._condition:
            self._condition.notify_all()

    def pending_event_count(self) -> int:
        with self._condition:
            return len(self._pending_events)

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._condition.notify_all()
        self._release_journal()

    def is_closed(self) -> bool:
        with self._condition:
            return self._closed

    def take_next_event(self, timeout_seconds: Optional[float]) -> Optional[dict[str, Any]]:
        return self.next(timeout_seconds)

    def accept(self, event: dict[str, Any]) -> bool:
        return self.put(event)

    def archived_events(self) -> list[dict[str, Any]]:
        return self.archived()

    def _dedupe_key_for(self, event: dict[str, Any]) -> Optional[str]:
        if not self._dedupe_by:
            return None
        field_value = event.get(self._dedupe_by)
        if field_value is None:
            return None
        return f"{type(field_value).__name__}:{field_value}"

    def _remember_dedupe_key(self, dedupe_key: str) -> None:
        self._seen_dedupe_keys[dedupe_key] = None
        while len(self._seen_dedupe_keys) > self._dedupe_memory_capacity:
            self._seen_dedupe_keys.popitem(last=False)

    def _journal_put(self, sequence: int, event: dict[str, Any], dedupe_key: Optional[str]) -> None:
        return None

    def _journal_done(self, sequence: int) -> None:
        return None

    def _journal_archive(self, archived_at: float, archived_event: dict[str, Any]) -> None:
        return None

    def _release_journal(self) -> None:
        return None


InMemoryEventInbox = MemoryInbox
