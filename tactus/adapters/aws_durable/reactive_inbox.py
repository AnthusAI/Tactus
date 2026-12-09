"""Store-backed implementations of the reactive inbox and outbox protocols.

Neither class holds state of its own between calls, so a replayed durable execution that
builds them again finds exactly what the previous invocation left in the store.
"""

import time
from typing import Any, Callable, Optional, Union

from tactus.adapters.aws_durable.reactive_store import (
    DurableInboxStore,
    DurableOutboxStore,
    StoredInboxEvent,
)
from tactus.reactive.event_inbox import (
    SinceValue,
    epoch_seconds_from_since_value,
    iso_text_from_epoch_seconds,
)
from tactus.reactive.event_outbox import validate_outbound_message


def dedupe_key_for_event(event: dict[str, Any], dedupe_by: Optional[str]) -> Optional[str]:
    """The same key the local inbox derives, so every front door agrees on what a duplicate is."""
    if not dedupe_by:
        return None
    field_value = event.get(dedupe_by)
    if field_value is None:
        return None
    return f"{type(field_value).__name__}:{field_value}"


class DurableInbox:
    """EventInbox over an external store.

    `next` never blocks: a durable function cannot sit in a call waiting for an event, so
    waiting is the durable event loop's job and `next` only looks at the store. The timeout
    argument is accepted for protocol compatibility and ignored.
    """

    def __init__(
        self,
        store: DurableInboxStore,
        clock: Callable[[], float] = time.time,
        dedupe_by: Optional[str] = None,
    ):
        self._store = store
        self._clock = clock
        self._dedupe_by = dedupe_by
        self._closed = False
        self._sequence_by_claimed_event_identity: dict[int, int] = {}

    @property
    def store(self) -> DurableInboxStore:
        return self._store

    def configure(
        self,
        dedupe_by: Optional[str] = None,
        archived_event_capacity: Optional[int] = None,
    ) -> None:
        self._dedupe_by = dedupe_by

    def put(self, event: dict[str, Any]) -> bool:
        if not isinstance(event, dict):
            raise TypeError("A reactive event must be a dict")
        return self._store.put_event(event, dedupe_key_for_event(event, self._dedupe_by))

    def accept(self, event: dict[str, Any]) -> bool:
        return self.put(event)

    def claim_next(self) -> Optional[StoredInboxEvent]:
        return self._store.claim_next_event()

    def next(self, timeout_seconds: Optional[float]) -> Optional[dict[str, Any]]:
        claimed_event = self._store.claim_next_event()
        if claimed_event is None:
            return None
        self._sequence_by_claimed_event_identity[id(claimed_event.event)] = claimed_event.sequence
        return claimed_event.event

    def done(self, event_or_sequence: Union[dict[str, Any], int]) -> None:
        if isinstance(event_or_sequence, dict):
            sequence = self._sequence_by_claimed_event_identity.pop(id(event_or_sequence), None)
            if sequence is None:
                return
        else:
            sequence = event_or_sequence
        self._store.mark_event_done(sequence)

    def archive(self, event: dict[str, Any]) -> None:
        self._store.archive_event(event, self._clock())

    def archived(
        self, since: SinceValue = None, source: Optional[str] = None
    ) -> list[dict[str, Any]]:
        return self._store.archived_events(epoch_seconds_from_since_value(since), source)

    def wake(self) -> None:
        return None

    def pending_event_count(self) -> int:
        return self._store.pending_event_count()

    def close(self) -> None:
        self._closed = True

    def is_closed(self) -> bool:
        return self._closed

    def archived_events(self) -> list[dict[str, Any]]:
        return self.archived()


class StoreBackedOutbox:
    """EventOutbox over an external store."""

    def __init__(self, store: DurableOutboxStore):
        self._store = store

    def enqueue(self, message: dict[str, Any]) -> bool:
        return self._store.enqueue_outbound(validate_outbound_message(message))

    def channels_with_queued_messages(self) -> list[str]:
        return self._store.outbound_channels_with_queued_messages()

    def head_of_channel(self, channel: str) -> Optional[dict[str, Any]]:
        return self._store.outbound_head_of_channel(channel)

    def record_dispatched(self, message: dict[str, Any], dispatched_at: float) -> None:
        self._store.settle_outbound(
            message,
            {
                **message,
                "status": "dispatched",
                "settled_at": iso_text_from_epoch_seconds(dispatched_at),
                "settled_at_epoch_seconds": dispatched_at,
            },
        )

    def record_denied(
        self,
        message: dict[str, Any],
        denying_rule_id: Optional[str],
        denial_reason: Optional[str],
        denied_at: float,
    ) -> None:
        self._store.settle_outbound(
            message,
            {
                **message,
                "status": "denied",
                "denying_rule_id": denying_rule_id,
                "denial_reason": denial_reason,
                "settled_at": iso_text_from_epoch_seconds(denied_at),
                "settled_at_epoch_seconds": denied_at,
            },
        )

    def last_dispatch_time(self, channel: str) -> Optional[float]:
        return self._store.last_outbound_dispatch_time(channel)

    def queued_message_count(self) -> int:
        return self._store.queued_outbound_count()

    def archived(self) -> list[dict[str, Any]]:
        return self._store.archived_outbound()

    def close(self) -> None:
        return None
