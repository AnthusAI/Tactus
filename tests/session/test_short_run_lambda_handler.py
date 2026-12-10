import json
from pathlib import Path

from tactus.session.lambda_handler import build_handler, build_handler_from_environment
from tests.session.support import FakeSessionTable

SUPPORT_AGENT_PATH = (
    Path(__file__).resolve().parents[2] / "examples" / "87-short-run-support-agent.tac"
)


def sqs_record(message_id, session_id, procedure_input):
    return {
        "messageId": message_id,
        "body": json.dumps({"session_id": session_id, "input": procedure_input}),
    }


def email_input(identifier):
    return {
        "kind": "email",
        "id": identifier,
        "from": "ada@example.org",
        "subject": "Refund please",
        "body": "hello",
    }


def test_a_batch_of_events_runs_in_order_and_fills_in_the_clock():
    table = FakeSessionTable()
    handler = build_handler(
        SUPPORT_AGENT_PATH, table, clock=lambda: 1700000000, mock_all_agents=True
    )
    response = handler(
        {
            "Records": [
                sqs_record("a", "desk", email_input("m-1")),
                sqs_record("b", "desk", email_input("m-1")),
            ]
        },
        None,
    )
    assert response == {"batchItemFailures": []}
    state = json.loads(table.items[("session#desk", "metadata")]["document_json"])["state"]
    assert state["emails_handled"] == 1
    assert state["last_email_epoch"] == 1700000000


def test_a_later_invocation_continues_the_same_session():
    table = FakeSessionTable()
    clock_seconds = [1700000000]
    handler = build_handler(
        SUPPORT_AGENT_PATH, table, clock=lambda: clock_seconds[0], mock_all_agents=True
    )
    handler({"session_id": "desk", "input": email_input("m-1")}, None)
    clock_seconds[0] = 1700009999
    tick_outcome = handler({"session_id": "desk", "input": {"kind": "tick"}}, None)
    assert tick_outcome["result"]["action"] == "alarm"


def test_a_failing_message_and_every_later_message_in_the_batch_are_reported_for_redelivery():
    table = FakeSessionTable()
    handler = build_handler(
        SUPPORT_AGENT_PATH, table, clock=lambda: 1700000000, mock_all_agents=True
    )
    response = handler(
        {
            "Records": [
                sqs_record("a", "desk", email_input("m-1")),
                {"messageId": "b", "body": "this is not json"},
                sqs_record("c", "desk", email_input("m-3")),
            ]
        },
        None,
    )
    assert response == {"batchItemFailures": [{"itemIdentifier": "b"}, {"itemIdentifier": "c"}]}


def test_the_handler_is_built_from_environment_variables(tmp_path, monkeypatch):
    table = FakeSessionTable()
    monkeypatch.setattr("tactus.session.lambda_handler.open_session_table", lambda name: table)
    handler = build_handler_from_environment(
        {"TACTUS_PROCEDURE_PATH": str(SUPPORT_AGENT_PATH), "TACTUS_SESSION_TABLE": "sessions"},
        mock_all_agents=True,
    )
    outcome = handler({"session_id": "desk", "input": {"kind": "tick"}}, None)
    assert outcome["status"] == "COMPLETED"


def test_model_key_is_read_from_the_configured_secret_when_not_already_set():
    from tactus.adapters.model_key_secret import load_model_key_from_secret_when_configured

    environment = {"TACTUS_MODEL_KEY_SECRET_ID": "my/secret"}
    load_model_key_from_secret_when_configured(
        environment, secret_reader=lambda secret_id: f"key-for-{secret_id}"
    )
    assert environment["OPENAI_API_KEY"] == "key-for-my/secret"


def test_model_key_secret_is_not_read_when_the_key_is_already_present_or_not_configured():
    from tactus.adapters.model_key_secret import load_model_key_from_secret_when_configured

    def reader_that_must_not_run(secret_id):
        raise AssertionError("secret should not be read")

    already_set = {"TACTUS_MODEL_KEY_SECRET_ID": "x", "OPENAI_API_KEY": "present"}
    load_model_key_from_secret_when_configured(already_set, secret_reader=reader_that_must_not_run)
    assert already_set["OPENAI_API_KEY"] == "present"
    load_model_key_from_secret_when_configured({}, secret_reader=reader_that_must_not_run)
