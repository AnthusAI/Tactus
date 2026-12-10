"""Paced, background delivery of queued outbound messages."""

import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from tactus.reactive.duration_text import parse_duration_seconds
from tactus.reactive.event_outbox import EventOutbox, MemoryOutbox, validate_outbound_message
from tactus.reactive.outbound_sinks import OutboundSink, log_outbound_sink

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DispatchAuthorization:
    """The verdict of the pre-dispatch authorization hook for one outbound message."""

    allowed: bool
    denying_rule_id: Optional[str] = None
    reason: Optional[str] = None


def allow_every_outbox_dispatch(message: dict[str, Any]) -> DispatchAuthorization:
    return DispatchAuthorization(allowed=True)


PreDispatchAuthorizer = Callable[[dict[str, Any]], DispatchAuthorization]
DeniedSendHandler = Callable[[dict[str, Any], DispatchAuthorization], None]
DispatchedSendHandler = Callable[[dict[str, Any]], None]


class OutboxDispatcher:
    """Queues messages from handlers and dispatches them in the background at each channel's pace.

    Handlers only enqueue, so they never wait on pacing. The single seam for policy is
    `authorize_before_dispatch`: it is asked about each message at the moment of dispatch,
    after pacing says the message is due, and a denial takes the denied-send path.
    """

    def __init__(
        self,
        outbox: Optional[EventOutbox] = None,
        clock: Callable[[], float] = time.time,
        authorize_before_dispatch: PreDispatchAuthorizer = allow_every_outbox_dispatch,
        on_denied_send: Optional[DeniedSendHandler] = None,
        on_dispatched_send: Optional[DispatchedSendHandler] = None,
    ):
        self.outbox: EventOutbox = outbox if outbox is not None else MemoryOutbox()
        self._clock = clock
        self.authorize_before_dispatch = authorize_before_dispatch
        self.on_denied_send = on_denied_send
        self.on_dispatched_send = on_dispatched_send
        self._pace_seconds_by_channel: dict[str, float] = {}
        self._channels_declared = False
        self._sinks: list[OutboundSink] = []
        self._condition = threading.Condition()
        self._dispatch_lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._stop_requested = False
        self.dispatched_message_count = 0
        self.denied_message_count = 0

    def configure_channels(self, channel_settings: dict[str, Any]) -> None:
        pace_seconds_by_channel: dict[str, float] = {}
        for channel_name, settings in channel_settings.items():
            pace_text = settings.get("pace") if isinstance(settings, dict) else None
            pace_seconds_by_channel[channel_name] = (
                parse_duration_seconds(pace_text) if pace_text is not None else 0.0
            )
        with self._condition:
            self._pace_seconds_by_channel = pace_seconds_by_channel
            self._channels_declared = True
            self._condition.notify_all()

    def add_sink(self, sink: OutboundSink) -> None:
        with self._condition:
            self._sinks.append(sink)

    def send(self, message: dict[str, Any]) -> bool:
        """Queue a message for later dispatch; False means its id was already queued."""
        well_formed_message = validate_outbound_message(message)
        with self._condition:
            if not self._channels_declared:
                raise ValueError("Outbox.send needs an Outbox { channels = ... } declaration")
            if well_formed_message["channel"] not in self._pace_seconds_by_channel:
                raise ValueError(
                    f"Outbox channel '{well_formed_message['channel']}' is not declared"
                )
        was_queued = self.outbox.enqueue(well_formed_message)
        if was_queued:
            self.wake()
        return was_queued

    def dispatch_due_messages(self) -> int:
        """Dispatch at most one due message per channel; returns how many were settled."""
        settled_count = 0
        if not self._channels_declared:
            return settled_count
        with self._dispatch_lock:
            for channel in self.outbox.channels_with_queued_messages():
                if self.seconds_until_channel_is_due(channel) > 0:
                    continue
                queued_message = self.outbox.head_of_channel(channel)
                if queued_message is None:
                    continue
                self._settle_due_message(queued_message)
                settled_count += 1
        return settled_count

    def seconds_until_channel_is_due(self, channel: str) -> float:
        last_dispatched_at = self.outbox.last_dispatch_time(channel)
        if last_dispatched_at is None:
            return 0.0
        pace_seconds = self._pace_seconds_by_channel.get(channel, 0.0)
        return max(0.0, last_dispatched_at + pace_seconds - self._clock())

    def seconds_until_next_dispatch(self) -> Optional[float]:
        if not self._channels_declared:
            return None
        queued_channels = self.outbox.channels_with_queued_messages()
        if not queued_channels:
            return None
        return min(self.seconds_until_channel_is_due(channel) for channel in queued_channels)

    def queued_message_count(self) -> int:
        return self.outbox.queued_message_count()

    def wake(self) -> None:
        with self._condition:
            self._condition.notify_all()

    def start(self) -> None:
        with self._condition:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_requested = False
            self._thread = threading.Thread(
                target=self._dispatch_until_stopped, name="reactive-outbox-dispatcher", daemon=True
            )
            self._thread.start()

    def stop(self, timeout_seconds: Optional[float] = 30.0) -> None:
        with self._condition:
            self._stop_requested = True
            self._condition.notify_all()
            dispatch_thread = self._thread
        if dispatch_thread is not None:
            dispatch_thread.join(timeout=timeout_seconds)
        self.outbox.close()

    def _dispatch_until_stopped(self) -> None:
        while True:
            with self._condition:
                if self._stop_requested:
                    return
            self.dispatch_due_messages()
            with self._condition:
                if self._stop_requested:
                    return
                self._condition.wait(timeout=self.seconds_until_next_dispatch())

    def _settle_due_message(self, queued_message: dict[str, Any]) -> None:
        try:
            authorization = self.authorize_before_dispatch(queued_message)
        except Exception as authorization_error:
            logger.error("Outbox authorization failed; denying the send: %s", authorization_error)
            authorization = DispatchAuthorization(
                allowed=False, reason=f"authorization failed: {authorization_error}"
            )
        if not authorization.allowed:
            self._settle_denied_message(queued_message, authorization)
            return
        self._deliver_to_sinks(queued_message)
        self.outbox.record_dispatched(queued_message, self._clock())
        self.dispatched_message_count += 1
        if self.on_dispatched_send is not None:
            try:
                self.on_dispatched_send(queued_message)
            except Exception as dispatched_handler_error:
                logger.error("Dispatched-send handler failed: %s", dispatched_handler_error)

    def _settle_denied_message(
        self, queued_message: dict[str, Any], authorization: DispatchAuthorization
    ) -> None:
        self.outbox.record_denied(
            queued_message, authorization.denying_rule_id, authorization.reason, self._clock()
        )
        self.denied_message_count += 1
        logger.warning(
            "[POLICY] Outbox send denied: channel=%s id=%s to=%s rule=%s reason=%s",
            queued_message.get("channel"),
            queued_message.get("id"),
            queued_message.get("to"),
            authorization.denying_rule_id,
            authorization.reason,
        )
        if self.on_denied_send is not None:
            try:
                self.on_denied_send(queued_message, authorization)
            except Exception as denied_handler_error:
                logger.error("Denied-send handler failed: %s", denied_handler_error)

    def _deliver_to_sinks(self, message: dict[str, Any]) -> None:
        with self._condition:
            sinks = list(self._sinks) or [log_outbound_sink]
        for sink in sinks:
            try:
                sink(dict(message))
            except Exception as sink_error:
                logger.error(
                    "Outbound sink failed for message %s: %s", message.get("id"), sink_error
                )
