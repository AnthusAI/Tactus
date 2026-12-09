"""The queue a reactive procedure reads events from."""

import collections
import threading
from typing import Any, Optional, Protocol

DEFAULT_ARCHIVED_EVENT_CAPACITY = 1000


class EventInbox(Protocol):
    """What the reactive event loop needs from an inbox."""

    def accept(self, event: dict[str, Any]) -> bool: ...

    def take_next_event(self, timeout_seconds: Optional[float]) -> Optional[dict[str, Any]]: ...

    def archive(self, event: dict[str, Any]) -> None: ...

    def archived_events(self) -> list[dict[str, Any]]: ...

    def pending_event_count(self) -> int: ...

    def close(self) -> None: ...

    def is_closed(self) -> bool: ...


class InMemoryEventInbox:
    """Thread-safe first-in-first-out inbox that keeps only a bounded archive."""

    def __init__(
        self,
        archived_event_capacity: int = DEFAULT_ARCHIVED_EVENT_CAPACITY,
    ):
        self._pending_events: collections.deque[dict[str, Any]] = collections.deque()
        self._archived_events: collections.deque[dict[str, Any]] = collections.deque(
            maxlen=archived_event_capacity
        )
        self._condition = threading.Condition()
        self._closed = False

    def accept(self, event: dict[str, Any]) -> bool:
        if not isinstance(event, dict):
            raise TypeError("A reactive event must be a dict")
        with self._condition:
            if self._closed:
                return False
            self._pending_events.append(event)
            self._condition.notify_all()
        return True

    def take_next_event(self, timeout_seconds: Optional[float]) -> Optional[dict[str, Any]]:
        with self._condition:
            if not self._pending_events and not self._closed:
                self._condition.wait(timeout=timeout_seconds)
            if self._pending_events:
                return self._pending_events.popleft()
            return None

    def archive(self, event: dict[str, Any]) -> None:
        with self._condition:
            self._archived_events.append(event)

    def archived_events(self) -> list[dict[str, Any]]:
        with self._condition:
            return list(self._archived_events)

    def pending_event_count(self) -> int:
        with self._condition:
            return len(self._pending_events)

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._condition.notify_all()

    def is_closed(self) -> bool:
        with self._condition:
            return self._closed
