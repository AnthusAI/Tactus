"""The front door of a reactive durable execution: store the event, then wake the execution.

A forwarder Lambda calls `InboxForwarder.forward` for every SQS message or EventBridge event.
The order is what makes the wake-up race free: the event is written to the store first, and
only then is the idle execution's registered callback read and completed. The execution does
the opposite on its side (register the callback, then look at the store), so whichever side
is later sees the other's write.
"""

import datetime
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Optional

from tactus.adapters.aws_durable.reactive_inbox import dedupe_key_for_event
from tactus.adapters.aws_durable.reactive_store import DurableInboxStore

logger = logging.getLogger(__name__)

BENIGN_CALLBACK_COMPLETION_ERROR_CODES = frozenset(
    {"ResourceNotFoundException", "CallbackTimeoutException"}
)
WAKE_PAYLOAD = json.dumps({"reason": "event"}).encode("utf-8")

CallbackCompleter = Callable[[str, bytes], None]


@dataclass(frozen=True)
class ForwardResult:
    """What forwarding one event did: stored or duplicate, and which callback was completed."""

    stored: bool
    completed_callback_id: Optional[str]
    callback_already_gone: bool = False


def lambda_callback_completer(lambda_client: Any) -> CallbackCompleter:
    """Complete a durable callback through a boto3-style Lambda client."""

    def complete_callback(callback_id: str, payload: bytes) -> None:
        lambda_client.send_durable_execution_callback_success(
            CallbackId=callback_id, Result=payload
        )

    return complete_callback


def is_benign_completion_error(error: Exception) -> bool:
    """A callback that already timed out or finished needs no wake-up; anything else is retried."""
    error_response = getattr(error, "response", None)
    if not isinstance(error_response, dict):
        return False
    return error_response.get("Error", {}).get("Code") in BENIGN_CALLBACK_COMPLETION_ERROR_CODES


class InboxForwarder:
    """Validates and stores events, then completes the idle execution's wake-up callback."""

    def __init__(
        self,
        store: DurableInboxStore,
        complete_callback: CallbackCompleter,
        dedupe_by: Optional[str] = None,
        accepted_sources: Optional[Iterable[str]] = None,
        clock: Callable[[], float] = time.time,
        is_benign_error: Callable[[Exception], bool] = is_benign_completion_error,
    ):
        self._store = store
        self._complete_callback = complete_callback
        self._dedupe_by = dedupe_by
        self._accepted_sources = None if accepted_sources is None else frozenset(accepted_sources)
        self._clock = clock
        self._is_benign_error = is_benign_error

    def forward(self, event: dict[str, Any]) -> ForwardResult:
        stamped_event = self._validated_and_stamped(event)
        stored = self._store.put_event(
            stamped_event, dedupe_key_for_event(stamped_event, self._dedupe_by)
        )
        return self._wake_idle_execution(stored)

    def request_stop(self) -> ForwardResult:
        self._store.request_stop()
        return self._wake_idle_execution(stored=False)

    def _validated_and_stamped(self, event: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(event, dict):
            raise TypeError("A reactive event must be a dict")
        event_source = event.get("source")
        if not isinstance(event_source, str) or not event_source:
            raise ValueError("A reactive event requires a non-empty string 'source'")
        if self._accepted_sources is not None and event_source not in self._accepted_sources:
            raise ValueError(f"Event source '{event_source}' is not declared in Inbox sources")
        stamped_event = dict(event)
        stamped_event.setdefault(
            "received_at",
            datetime.datetime.fromtimestamp(self._clock(), datetime.timezone.utc).isoformat(),
        )
        return stamped_event

    def _wake_idle_execution(self, stored: bool) -> ForwardResult:
        wake_record = self._store.read_wake_callback()
        if wake_record is None:
            return ForwardResult(stored=stored, completed_callback_id=None)
        try:
            self._complete_callback(wake_record.callback_id, WAKE_PAYLOAD)
        except Exception as completion_error:
            if not self._is_benign_error(completion_error):
                raise
            logger.info("Wake callback %s was already gone", wake_record.callback_id)
            self._store.clear_wake_callback(wake_record.callback_id)
            return ForwardResult(
                stored=stored,
                completed_callback_id=wake_record.callback_id,
                callback_already_gone=True,
            )
        self._store.clear_wake_callback(wake_record.callback_id)
        return ForwardResult(stored=stored, completed_callback_id=wake_record.callback_id)
