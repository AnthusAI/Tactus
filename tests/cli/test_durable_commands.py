from tactus.adapters.aws_durable.reactive_dynamodb_store import DynamoDbReactiveStore
from tactus.adapters.aws_durable.reactive_store import WakeCallbackRecord
from tactus.cli.commands.durable import reactive_status, stop_reactive_execution
from tests.adapters.aws_durable.reactive_support import FakeDynamoTable, RecordingLambdaClient


def idle_store():
    store = DynamoDbReactiveStore(FakeDynamoTable(), "chat-desk")
    store.register_wake_callback(
        WakeCallbackRecord(
            callback_id="cb-1", registered_at_epoch_seconds=1.0, wake_deadline_epoch_seconds=None
        )
    )
    return store


def test_status_shows_an_idle_execution_with_nothing_queued():
    status = reactive_status(idle_store())
    assert status["idle_waiting_for_events"] is True
    assert status["stop_requested"] is False
    assert status["pending_events"] == 0
    assert status["queued_outbound_messages"] == 0


def test_stop_sets_the_flag_and_wakes_the_idle_execution():
    store = idle_store()
    client = RecordingLambdaClient()
    outcome = stop_reactive_execution(store, lambda: client)
    assert outcome["woke_execution"] is True
    assert client.completed == ["cb-1"]
    assert store.is_stop_requested()
    store.clear_stop_request()
    assert not store.is_stop_requested()
