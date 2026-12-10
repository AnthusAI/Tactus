import json
import queue
import threading
import time
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional

from aws_durable_execution_sdk_python_testing.runner import DurableFunctionTestRunner

from tactus.adapters.aws_durable.reactive_forwarder import InboxForwarder
from tactus.adapters.aws_durable.reactive_handler import create_reactive_durable_handler
from tactus.adapters.aws_durable.reactive_outbound_sinks import CallableOutboundSink
from tactus.adapters.aws_durable.reactive_store import InMemoryReactiveStore
from tactus.core.mocking import MockManager

EXECUTION_TIMEOUT_SECONDS = 60
WAIT_POLL_SECONDS = 0.01


class FakeClientError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeDynamoTable:
    """Implements the slice of the boto3 Table API the store uses, with its sharp edges."""

    def __init__(self):
        self.items: Dict[tuple, Dict[str, Any]] = {}
        self._lock = threading.RLock()
        self.call_log: List[str] = []

    @staticmethod
    def _reject_floats(item: Dict[str, Any]) -> None:
        for attribute_value in item.values():
            if isinstance(attribute_value, float):
                raise TypeError("Float types are not supported. Use Decimal types instead.")

    @staticmethod
    def _as_stored(item: Dict[str, Any]) -> Dict[str, Any]:
        return {
            name: (
                Decimal(value) if isinstance(value, int) and not isinstance(value, bool) else value
            )
            for name, value in item.items()
        }

    def put_item(self, Item, ConditionExpression=None, **ignored):
        self._reject_floats(Item)
        with self._lock:
            self.call_log.append("put_item")
            key = (Item["inbox_id"], Item["record_key"])
            if ConditionExpression == "attribute_not_exists(record_key)" and key in self.items:
                raise FakeClientError("ConditionalCheckFailedException")
            self.items[key] = self._as_stored(Item)

    def get_item(self, Key, ConsistentRead=False):
        with self._lock:
            stored = self.items.get((Key["inbox_id"], Key["record_key"]))
            return {"Item": dict(stored)} if stored is not None else {}

    def delete_item(self, Key, ConditionExpression=None, ExpressionAttributeValues=None, **ignored):
        with self._lock:
            key = (Key["inbox_id"], Key["record_key"])
            if ConditionExpression is not None:
                stored = self.items.get(key)
                expected = ExpressionAttributeValues[":expected_record_json"]
                if stored is None or stored.get("record_json") != expected:
                    raise FakeClientError("ConditionalCheckFailedException")
            self.items.pop(key, None)

    def update_item(
        self, Key, UpdateExpression, ExpressionAttributeValues, ReturnValues, **ignored
    ):
        assert UpdateExpression == "ADD counter_value :increment"
        with self._lock:
            key = (Key["inbox_id"], Key["record_key"])
            stored = self.items.setdefault(key, {**Key, "counter_value": Decimal(0)})
            stored["counter_value"] = (
                stored["counter_value"] + ExpressionAttributeValues[":increment"]
            )
            return {"Attributes": {"counter_value": stored["counter_value"]}}

    def query(
        self,
        KeyConditionExpression,
        ExpressionAttributeValues,
        ConsistentRead=False,
        Limit=None,
        ExclusiveStartKey=None,
        Select=None,
    ):
        assert KeyConditionExpression == "inbox_id = :inbox_id AND begins_with(record_key, :prefix)"
        inbox_id = ExpressionAttributeValues[":inbox_id"]
        prefix = ExpressionAttributeValues[":prefix"]
        with self._lock:
            self.call_log.append("query")
            matching = sorted(
                (key, item)
                for key, item in self.items.items()
                if key[0] == inbox_id and key[1].startswith(prefix)
            )
        if ExclusiveStartKey is not None:
            start = (ExclusiveStartKey["inbox_id"], ExclusiveStartKey["record_key"])
            matching = [pair for pair in matching if pair[0] > start]
        page = matching if Limit is None else matching[:Limit]
        response: Dict[str, Any] = {}
        if Limit is not None and len(matching) > Limit:
            last_key = page[-1][0]
            response["LastEvaluatedKey"] = {"inbox_id": last_key[0], "record_key": last_key[1]}
        if Select == "COUNT":
            response["Count"] = len(page)
        else:
            response["Items"] = [dict(item) for _, item in page]
            response["Count"] = len(page)
        return response


class FakeClock:
    def __init__(self, start_epoch_seconds: float = 1_800_000_000.0):
        self._epoch_seconds = start_epoch_seconds
        self._lock = threading.Lock()

    def __call__(self) -> float:
        with self._lock:
            return self._epoch_seconds

    def advance(self, seconds: float) -> None:
        with self._lock:
            self._epoch_seconds += seconds

    def set(self, epoch_seconds: float) -> None:
        with self._lock:
            self._epoch_seconds = epoch_seconds


class RecordingSink(CallableOutboundSink):
    def __init__(self):
        self.delivered: List[Dict[str, Any]] = []
        self.failures_to_raise = 0
        super().__init__(self._record)

    def _record(self, message):
        if self.failures_to_raise > 0:
            self.failures_to_raise -= 1
            raise RuntimeError("sink unavailable")
        self.delivered.append(message)


class RecordingLambdaClient:
    def __init__(self, runner=None):
        self.runner = runner
        self.completed: List[str] = []
        self.error_to_raise: Optional[Exception] = None

    def send_durable_execution_callback_success(self, CallbackId, Result):
        if self.error_to_raise is not None:
            raise self.error_to_raise
        self.completed.append(CallbackId)
        if self.runner is not None:
            try:
                self.runner.send_callback_success(CallbackId, Result)
            except Exception as runner_error:
                raise FakeClientError("ResourceNotFoundException") from runner_error


def mock_agent_configurator(agent_to_messages: Dict[str, List[str]]):
    def configure(runtime, scope):
        runtime.mock_manager = MockManager()
        runtime.external_agent_mocks = {
            agent_name: [{"message": message} for message in messages]
            for agent_name, messages in agent_to_messages.items()
        }

    return configure


class ReactiveHarness:
    """Drives a reactive durable handler under the SDK test runner with a fake clock."""

    def __init__(
        self,
        source: str,
        store: Optional[InMemoryReactiveStore] = None,
        clock: Optional[FakeClock] = None,
        sink: Optional[RecordingSink] = None,
        dedupe_by: Optional[str] = "id",
        accepted_sources=None,
        **handler_options,
    ):
        self.clock = clock or FakeClock()
        self.store = store or InMemoryReactiveStore(clock=self.clock)
        self.sink = sink or RecordingSink()
        self.lambda_client = RecordingLambdaClient()
        self.forwarder = InboxForwarder(
            self.store,
            lambda callback_id, payload: self.lambda_client.send_durable_execution_callback_success(
                callback_id, payload
            ),
            dedupe_by=dedupe_by,
            accepted_sources=accepted_sources,
            clock=self.clock,
        )
        self.handler = create_reactive_durable_handler(
            source, store=self.store, sink=self.sink, clock=self.clock, **handler_options
        )
        self.wake_records: "queue.Queue" = queue.Queue()
        if hasattr(self.store, "wake_registration_listeners"):
            self.store.wake_registration_listeners.append(self.wake_records.put)
        else:
            register_wake_callback = self.store.register_wake_callback

            def register_and_announce(record):
                register_wake_callback(record)
                self.wake_records.put(record)

            self.store.register_wake_callback = register_and_announce

    def __enter__(self):
        self.runner = DurableFunctionTestRunner(handler=self.handler)
        self.runner.__enter__()
        self.lambda_client.runner = self.runner
        self._recorded_callback_options: List[Any] = []
        executor = self.runner._executor
        original_schedule = executor._schedule_callback_timeouts

        def record_and_schedule(execution_arn, callback_options, callback_id):
            self._recorded_callback_options.append(callback_options)
            return original_schedule(execution_arn, callback_options, callback_id)

        executor._schedule_callback_timeouts = record_and_schedule
        return self

    def callback_options_seen(self):
        return list(self._recorded_callback_options)

    def __exit__(self, *exc_info):
        self.runner.__exit__(*exc_info)

    def start(self) -> str:
        self.execution_arn = self.runner.run_async(
            input=json.dumps({}), execution_timeout=EXECUTION_TIMEOUT_SECONDS
        )
        return self.execution_arn

    def wait_until_idle(self, timeout_seconds: float = 20.0):
        return self.wake_records.get(timeout=timeout_seconds)

    def drain_wake_records(self):
        while not self.wake_records.empty():
            self.wake_records.get_nowait()

    def settle(self, seconds: float = 0.4):
        time.sleep(seconds)

    def expire_wake_callback(self, wake_record):
        """Make the test runner time the callback out exactly as a real callback timeout would."""
        self.settle()
        self.runner._executor._on_callback_timeout(self.execution_arn, wake_record.callback_id)

    def finish(self):
        return self.runner.wait_for_result(self.execution_arn, timeout=EXECUTION_TIMEOUT_SECONDS)


def wait_for(predicate: Callable[[], bool], timeout_seconds: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(WAIT_POLL_SECONDS)
    return False
