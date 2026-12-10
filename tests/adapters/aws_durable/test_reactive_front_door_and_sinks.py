import json
import time

import pytest
from aws_durable_execution_sdk_python_testing.runner import DurableFunctionTestRunner

from tactus.adapters.aws_durable import (
    DynamoDbReactiveStore,
    InboxForwarder,
    InMemoryReactiveStore,
    SqsOutboundSink,
    WakeCallbackRecord,
    lambda_callback_completer,
)
from tactus.adapters.aws_durable.lambda_handler import LambdaHandlerConfigurationError
from tactus.adapters.aws_durable.reactive_lambda_handler import (
    INBOX_ID_ENVIRONMENT_VARIABLE,
    OUTBOUND_QUEUE_FIFO_ENVIRONMENT_VARIABLE,
    OUTBOUND_QUEUE_URL_ENVIRONMENT_VARIABLE,
    TABLE_NAME_ENVIRONMENT_VARIABLE,
    build_reactive_handler_from_environment,
)
from tactus.adapters.aws_durable.lambda_handler import PROCEDURE_PATH_ENVIRONMENT_VARIABLE
from tests.adapters.aws_durable.reactive_support import (
    FakeClientError,
    FakeClock,
    FakeDynamoTable,
    ReactiveHarness,
    wait_for,
)

from tests.adapters.aws_durable.test_reactive_idle_wait import ECHO_DESK, email
from tests.adapters.aws_durable.test_reactive_refund_desk import REFUND_DESK_PATH

RUNNER_SETTLE_SECONDS = 0.4


class FakeSqsClient:
    def __init__(self):
        self.sent = []

    def send_message(self, **arguments):
        self.sent.append(arguments)


class FakeLambdaClient:
    def __init__(self):
        self.calls = []

    def send_durable_execution_callback_success(self, CallbackId, Result):
        self.calls.append((CallbackId, Result))


def test_forwarder_stores_the_event_before_completing_the_registered_callback():
    store = InMemoryReactiveStore()
    store.register_wake_callback(WakeCallbackRecord("cb-1", 1.0, None))
    order = []

    def completer(callback_id, payload):
        order.append(("complete", store.pending_event_count()))

    forwarder = InboxForwarder(store, completer, dedupe_by="id", accepted_sources=["email"])
    result = forwarder.forward(email("m-1"))

    assert order == [("complete", 1)]
    assert result.stored is True and result.completed_callback_id == "cb-1"
    stored = store.claim_next_event().event
    assert stored["received_at"].endswith("+00:00")
    assert store.read_wake_callback() is None


def test_forwarder_rejects_undeclared_sources_and_malformed_events():
    forwarder = InboxForwarder(InMemoryReactiveStore(), lambda *_: None, accepted_sources=["email"])
    with pytest.raises(ValueError, match="not declared"):
        forwarder.forward({"source": "sms"})
    with pytest.raises(ValueError, match="non-empty string"):
        forwarder.forward({"id": "x"})
    with pytest.raises(TypeError):
        forwarder.forward("not an event")


def test_forwarder_without_a_registered_callback_only_stores():
    store = InMemoryReactiveStore()
    result = InboxForwarder(store, lambda *_: pytest.fail("no callback to complete")).forward(
        {"source": "email"}
    )
    assert result.stored is True and result.completed_callback_id is None


def test_forwarder_tolerates_a_callback_that_is_already_gone_but_retries_other_errors():
    store = InMemoryReactiveStore()
    store.register_wake_callback(WakeCallbackRecord("cb-1", 1.0, None))

    def gone(callback_id, payload):
        raise FakeClientError("ResourceNotFoundException")

    result = InboxForwarder(store, gone).forward({"source": "email"})
    assert result.callback_already_gone is True
    assert store.read_wake_callback() is None

    store.register_wake_callback(WakeCallbackRecord("cb-2", 2.0, None))

    def throttled(callback_id, payload):
        raise FakeClientError("TooManyRequestsException")

    with pytest.raises(FakeClientError):
        InboxForwarder(store, throttled).forward({"source": "email"})
    assert store.read_wake_callback().callback_id == "cb-2"


def test_a_redelivered_duplicate_still_wakes_the_execution():
    store = InMemoryReactiveStore()
    forwarder = InboxForwarder(store, lambda *_: None, dedupe_by="id")
    forwarder.forward(email("m-1"))
    store.register_wake_callback(WakeCallbackRecord("cb-9", 1.0, None))
    completed = []
    redelivery = InboxForwarder(
        store, lambda callback_id, payload: completed.append(callback_id), dedupe_by="id"
    ).forward(email("m-1"))

    assert redelivery.stored is False
    assert completed == ["cb-9"]


def test_lambda_callback_completer_calls_the_durable_callback_success_api():
    lambda_client = FakeLambdaClient()
    lambda_callback_completer(lambda_client)("cb-1", b'{"reason": "event"}')
    assert lambda_client.calls == [("cb-1", b'{"reason": "event"}')]


def test_stop_request_wakes_the_idle_execution():
    store = InMemoryReactiveStore()
    store.register_wake_callback(WakeCallbackRecord("cb-1", 1.0, None))
    completed = []
    InboxForwarder(store, lambda callback_id, payload: completed.append(callback_id)).request_stop()
    assert store.is_stop_requested() and completed == ["cb-1"]


def test_sqs_sink_sends_the_message_as_json_with_channel_attributes():
    sqs_client = FakeSqsClient()
    SqsOutboundSink(sqs_client, "https://sqs/queue").deliver(
        {"channel": "email", "id": "m-1", "to": "a", "body": "b"}
    )
    sent = sqs_client.sent[0]
    assert sent["QueueUrl"] == "https://sqs/queue"
    assert json.loads(sent["MessageBody"])["id"] == "m-1"
    assert sent["MessageAttributes"]["channel"]["StringValue"] == "email"
    assert "MessageGroupId" not in sent


def test_sqs_sink_uses_the_message_id_for_fifo_deduplication():
    sqs_client = FakeSqsClient()
    SqsOutboundSink(sqs_client, "https://sqs/q.fifo", fifo_queue=True).deliver(
        {"channel": "email", "id": "m-1", "to": "a", "body": "b"}
    )
    assert sqs_client.sent[0]["MessageGroupId"] == "email"
    assert sqs_client.sent[0]["MessageDeduplicationId"] == "m-1"


def test_the_environment_entry_point_wires_dynamodb_and_sqs_and_runs_the_unchanged_example(
    tmp_path,
):
    table = FakeDynamoTable()
    sqs_client = FakeSqsClient()
    environment = {
        PROCEDURE_PATH_ENVIRONMENT_VARIABLE: str(REFUND_DESK_PATH),
        TABLE_NAME_ENVIRONMENT_VARIABLE: "inbox-table",
        OUTBOUND_QUEUE_URL_ENVIRONMENT_VARIABLE: "https://sqs/outbound.fifo",
        OUTBOUND_QUEUE_FIFO_ENVIRONMENT_VARIABLE: "true",
        INBOX_ID_ENVIRONMENT_VARIABLE: "support-desk",
    }
    handler = build_reactive_handler_from_environment(
        environment, table=table, sqs_client=sqs_client, clock=FakeClock()
    )

    store = DynamoDbReactiveStore(table, "support-desk")
    forwarder = InboxForwarder(
        store,
        lambda callback_id, payload: runner.send_callback_success(callback_id, payload),
        dedupe_by="id",
        accepted_sources=["email", "heartbeat"],
    )
    with DurableFunctionTestRunner(handler=handler) as runner:
        execution_arn = runner.run_async(input=json.dumps({}), execution_timeout=60)
        assert wait_for(lambda: store.read_wake_callback() is not None)
        first_callback = store.read_wake_callback().callback_id
        time.sleep(RUNNER_SETTLE_SECONDS)
        forwarder.forward(
            {"source": "email", "id": "m-1", "subject": "Refund please", "from": "ada@example.org"}
        )
        assert wait_for(lambda: len(sqs_client.sent) == 1)
        assert wait_for(
            lambda: store.read_wake_callback() is not None
            and store.read_wake_callback().callback_id != first_callback
        )
        time.sleep(RUNNER_SETTLE_SECONDS)
        forwarder.request_stop()
        result = runner.wait_for_result(execution_arn, timeout=60)

    assert result.status.value == "SUCCEEDED", result.error
    sent = sqs_client.sent[0]
    assert json.loads(sent["MessageBody"])["id"] == "refund-reply-m-1"
    assert sent["MessageDeduplicationId"] == "refund-reply-m-1"


def test_the_environment_entry_point_reports_missing_configuration(tmp_path):
    procedure_file = tmp_path / "desk.tac"
    procedure_file.write_text(ECHO_DESK)
    with pytest.raises(LambdaHandlerConfigurationError, match=TABLE_NAME_ENVIRONMENT_VARIABLE):
        build_reactive_handler_from_environment(
            {PROCEDURE_PATH_ENVIRONMENT_VARIABLE: str(procedure_file)},
            table=FakeDynamoTable(),
            sqs_client=FakeSqsClient(),
        )
    with pytest.raises(
        LambdaHandlerConfigurationError, match=OUTBOUND_QUEUE_URL_ENVIRONMENT_VARIABLE
    ):
        build_reactive_handler_from_environment(
            {
                PROCEDURE_PATH_ENVIRONMENT_VARIABLE: str(procedure_file),
                TABLE_NAME_ENVIRONMENT_VARIABLE: "t",
            },
            table=FakeDynamoTable(),
            sqs_client=FakeSqsClient(),
        )


def test_the_reactive_desk_also_runs_over_the_dynamodb_store_with_a_race_window_arrival():
    table = FakeDynamoTable()
    clock = FakeClock()
    store = DynamoDbReactiveStore(table, "desk", clock=clock)
    harness = ReactiveHarness(ECHO_DESK, store=store, clock=clock)
    original_register = store.register_wake_callback
    registrations = []

    def register_and_inject_an_event_once(record):
        original_register(record)
        registrations.append(record.callback_id)
        if len(registrations) == 1:
            store.put_event({**email("m-race"), "received_at": "x"}, "str:m-race")
        else:
            store.request_stop()

    store.register_wake_callback = register_and_inject_an_event_once
    with harness:
        harness.start()
        result = harness.finish()

    assert result.status.value == "SUCCEEDED", result.error
    assert json.loads(result.result)["handled_event_count"] == 1
    assert [message["id"] for message in harness.sink.delivered] == ["reply-m-race"]
    assert store.pending_event_count() == 0
