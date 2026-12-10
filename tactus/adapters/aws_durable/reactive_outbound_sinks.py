"""Where policy-approved outbound messages leave a reactive durable execution."""

import json
import logging
from typing import Any, Callable, Optional, Protocol

from tactus.reactive.outbox_dispatcher import (
    DispatchAuthorization,
    OutboxDispatcher,
    PreDispatchAuthorizer,
    allow_every_outbox_dispatch,
)
from tactus.reactive.event_outbox import EventOutbox

logger = logging.getLogger(__name__)

DEFAULT_DELIVERY_ATTEMPTS = 3
DEFAULT_DELIVERY_RETRY_DELAY_SECONDS = 30.0


class OutboundDeliveryError(Exception):
    """A sink could not deliver a message; the message stays queued and is tried again."""


class DurableOutboundSink(Protocol):
    """Delivers one dispatched message. It must raise if the message was not accepted."""

    def deliver(self, message: dict[str, Any]) -> None: ...


class CallableOutboundSink:
    """Adapts a plain function to the sink interface."""

    def __init__(self, deliver_message: Callable[[dict[str, Any]], None]):
        self._deliver_message = deliver_message

    def deliver(self, message: dict[str, Any]) -> None:
        self._deliver_message(message)


class SqsOutboundSink:
    """Sends each message as one SQS message whose body is the message as JSON.

    `sqs_client` is anything shaped like a boto3 SQS client. For a FIFO queue the message
    id becomes the deduplication id and the channel the message group, so a message that is
    delivered twice after a crash is dropped by SQS and order within a channel is kept.
    """

    def __init__(self, sqs_client: Any, queue_url: str, fifo_queue: bool = False):
        self._sqs_client = sqs_client
        self._queue_url = queue_url
        self._fifo_queue = fifo_queue

    def deliver(self, message: dict[str, Any]) -> None:
        send_arguments: dict[str, Any] = {
            "QueueUrl": self._queue_url,
            "MessageBody": json.dumps(message, default=str),
            "MessageAttributes": {
                "channel": {"DataType": "String", "StringValue": str(message["channel"])},
                "message_id": {"DataType": "String", "StringValue": str(message["id"])},
            },
        }
        if self._fifo_queue:
            send_arguments["MessageGroupId"] = str(message["channel"])
            send_arguments["MessageDeduplicationId"] = str(message["id"])
        self._sqs_client.send_message(**send_arguments)


class DurableOutboxDispatcher(OutboxDispatcher):
    """Dispatches due messages synchronously to one sink, with no background thread.

    A failed delivery is retried a few times at once. If it still fails the message stays
    at the head of its channel, nothing is recorded, and the channel is not due again until
    `delivery_retry_delay_seconds` have passed, which is reported through
    `next_dispatch_epoch_seconds` so the idle wait wakes up in time to try again.
    """

    def __init__(
        self,
        outbox: EventOutbox,
        sink: DurableOutboundSink,
        clock: Callable[[], float],
        authorize_before_dispatch: PreDispatchAuthorizer = allow_every_outbox_dispatch,
        on_denied_send: Optional[Callable[[dict[str, Any], DispatchAuthorization], None]] = None,
        on_dispatched_send: Optional[Callable[[dict[str, Any]], None]] = None,
        delivery_attempts: int = DEFAULT_DELIVERY_ATTEMPTS,
        delivery_retry_delay_seconds: float = DEFAULT_DELIVERY_RETRY_DELAY_SECONDS,
    ):
        super().__init__(
            outbox=outbox,
            clock=clock,
            authorize_before_dispatch=authorize_before_dispatch,
            on_denied_send=on_denied_send,
            on_dispatched_send=on_dispatched_send,
        )
        self._durable_sink = sink
        self._delivery_attempts = delivery_attempts
        self._delivery_retry_delay_seconds = delivery_retry_delay_seconds
        self._retry_not_before_by_channel: dict[str, float] = {}
        self.failed_delivery_count = 0

    def start(self) -> None:
        return None

    def seconds_until_channel_is_due(self, channel: str) -> float:
        paced_seconds = super().seconds_until_channel_is_due(channel)
        retry_not_before = self._retry_not_before_by_channel.get(channel)
        if retry_not_before is None:
            return paced_seconds
        return max(paced_seconds, retry_not_before - self._clock())

    def next_dispatch_epoch_seconds(self) -> Optional[float]:
        seconds_until_next = self.seconds_until_next_dispatch()
        if seconds_until_next is None:
            return None
        return self._clock() + seconds_until_next

    def drain_due_messages(self) -> dict[str, Any]:
        dispatched_before = self.dispatched_message_count
        denied_before = self.denied_message_count
        failed_before = self.failed_delivery_count
        while self.dispatch_due_messages() > 0:
            pass
        return {
            "dispatched": self.dispatched_message_count - dispatched_before,
            "denied": self.denied_message_count - denied_before,
            "failed_deliveries": self.failed_delivery_count - failed_before,
            "next_due_epoch_seconds": self.next_dispatch_epoch_seconds(),
        }

    def _settle_due_message(self, queued_message: dict[str, Any]) -> None:
        try:
            super()._settle_due_message(queued_message)
        except OutboundDeliveryError as delivery_error:
            self.failed_delivery_count += 1
            self._retry_not_before_by_channel[queued_message["channel"]] = (
                self._clock() + self._delivery_retry_delay_seconds
            )
            logger.error(
                "Outbound delivery of %s failed, will retry: %s",
                queued_message.get("id"),
                delivery_error,
            )
            return
        self._retry_not_before_by_channel.pop(queued_message["channel"], None)

    def _deliver_to_sinks(self, message: dict[str, Any]) -> None:
        last_error: Optional[Exception] = None
        for _ in range(max(1, self._delivery_attempts)):
            try:
                self._durable_sink.deliver(dict(message))
                return
            except Exception as sink_error:
                last_error = sink_error
        raise OutboundDeliveryError(str(last_error)) from last_error
