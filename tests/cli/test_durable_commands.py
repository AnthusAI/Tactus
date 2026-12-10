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


class DurableRunsClient:
    def __init__(self):
        self.stopped = []

    def get_alias(self, FunctionName, Name):
        return {"FunctionVersion": "2"}

    def list_durable_executions_by_function(self, FunctionName, Statuses, Marker=None):
        assert len(Statuses) == 1, "the API filters by one status per call"
        if Statuses != ["RUNNING"]:
            return {"DurableExecutions": []}
        base = "arn:aws:lambda:us-east-2:1:function:desk:{v}/durable-execution/{n}/id-{n}"
        if Marker is None:
            return {
                "DurableExecutions": [
                    {
                        "DurableExecutionName": "old",
                        "DurableExecutionArn": base.format(v="1", n="old"),
                        "Status": "RUNNING",
                    }
                ],
                "NextMarker": "m",
            }
        return {
            "DurableExecutions": [
                {
                    "DurableExecutionName": "new",
                    "DurableExecutionArn": base.format(v="2", n="new"),
                    "Status": "RUNNING",
                }
            ]
        }

    def stop_durable_execution(self, DurableExecutionArn, Error):
        self.stopped.append(DurableExecutionArn)


def test_runs_marks_the_ones_that_will_resume_on_an_older_version():
    from tactus.cli.commands.durable import runs_with_current_version

    version, runs = runs_with_current_version(DurableRunsClient(), "desk", "live")
    assert version == "2"
    assert {run["name"]: run["on_current_version"] for run in runs} == {"old": False, "new": True}


def test_stop_runs_stops_only_the_runs_on_older_versions(monkeypatch):
    from typer.testing import CliRunner

    from tactus.cli.commands import durable

    client = DurableRunsClient()
    monkeypatch.setattr(durable, "lambda_client", lambda region: client)
    result = CliRunner().invoke(
        durable.app, ["stop-runs", "--function", "desk", "--older-than-alias", "--yes"]
    )
    assert result.exit_code == 0, result.output
    assert len(client.stopped) == 1 and ":desk:1/" in client.stopped[0]
