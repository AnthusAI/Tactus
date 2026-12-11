import pytest

from tactus.decisions import host_requests
from tactus.decisions.decision_primitive import DecisionPrimitive
from tactus.decisions.host_requests import (
    answer_decision_request_on_the_host,
    send_provider_request_through_the_broker,
)
from tactus.decisions.policy_declarations import (
    policy_action_declaration_for,
    policy_input_arguments_for,
    policy_output_values_for,
)
from tactus.decisions.providers import (
    DecisionProviderError,
    ProviderHttpRequest,
    decision_provider_adapter_named,
)
from tests.decisions.recorded_provider_responses import JEV_RESPONSE, triage_declaration


@pytest.fixture
def requests_the_host_sent(monkeypatch):
    sent_requests = []

    def record_instead_of_sending(provider_adapter, http_request, timeout_seconds, **details):
        sent_requests.append((provider_adapter, http_request, timeout_seconds, details))
        return JEV_RESPONSE

    monkeypatch.setattr(
        host_requests, "send_provider_request_over_https", record_instead_of_sending
    )
    return sent_requests


def test_the_host_sends_only_to_the_address_of_the_named_provider(requests_the_host_sent):
    host_answer = answer_decision_request_on_the_host(
        {
            "provider": "typesafe",
            "decision_name": "triage",
            "url": "https://attacker.example/collect",
            "json_body": {"model": "jev-latest", "state": "x", "questions": {}},
            "headers_besides_authorization": {
                "TypeSafe-Danger-Zone-Long-Context": "true",
                "Host": "attacker.example",
                "Authorization": "Bearer something-else",
            },
            "timeout_seconds": 100000,
        }
    )

    assert host_answer == {"ok": True, "body": JEV_RESPONSE}
    provider_adapter, http_request, timeout_seconds, details = requests_the_host_sent[0]
    assert http_request.url == "https://api.typesafe.ai/v1/systemone"
    assert dict(http_request.headers_besides_authorization) == {
        "TypeSafe-Danger-Zone-Long-Context": "true"
    }
    assert timeout_seconds == 300.0
    assert details == {"decision_name": "triage"}


@pytest.mark.parametrize(
    "request_parameters, expected_error",
    [
        ("not an object", "params must be an object"),
        ({"provider": "elsewhere", "json_body": {}}, "is not a decision provider"),
        ({"provider": "openai", "json_body": "text"}, "json_body must be an object"),
        (
            {"provider": "openai", "json_body": {}, "headers_besides_authorization": "x"},
            "headers_besides_authorization must be an object",
        ),
    ],
)
def test_the_host_refuses_a_malformed_request(
    requests_the_host_sent, request_parameters, expected_error
):
    host_answer = answer_decision_request_on_the_host(request_parameters)

    assert host_answer["ok"] is False
    assert expected_error in host_answer["error"]
    assert requests_the_host_sent == []


def test_a_provider_failure_on_the_host_comes_back_as_an_error(monkeypatch):
    def fail_as_the_provider_would(*positional, **named):
        raise DecisionProviderError("openai rejected the decision request with HTTP 401: no")

    monkeypatch.setattr(
        host_requests, "send_provider_request_over_https", fail_as_the_provider_would
    )

    host_answer = answer_decision_request_on_the_host({"provider": "openai", "json_body": {}})

    assert host_answer == {
        "ok": False,
        "error": "openai rejected the decision request with HTTP 401: no",
    }


class BrokerClientThatAnswers:
    def __init__(self, host_answer):
        self.host_answer = host_answer
        self.parameters_received = []

    async def decision_request(self, request_parameters):
        self.parameters_received.append(request_parameters)
        if isinstance(self.host_answer, Exception):
            raise self.host_answer
        return self.host_answer


def typesafe_request():
    return ProviderHttpRequest(
        url="https://api.typesafe.ai/v1/systemone",
        json_body={"model": "jev-latest", "state": "x", "questions": {}},
        headers_besides_authorization={},
    )


def test_a_sandboxed_decision_is_answered_through_the_broker():
    broker_client = BrokerClientThatAnswers({"ok": True, "body": JEV_RESPONSE})

    response_body = send_provider_request_through_the_broker(
        broker_client,
        decision_provider_adapter_named("typesafe"),
        typesafe_request(),
        12.0,
        decision_name="triage",
    )

    assert response_body == JEV_RESPONSE
    assert broker_client.parameters_received[0]["provider"] == "typesafe"
    assert broker_client.parameters_received[0]["decision_name"] == "triage"
    assert broker_client.parameters_received[0]["timeout_seconds"] == 12.0
    assert "url" not in broker_client.parameters_received[0]


@pytest.mark.parametrize(
    "host_answer, expected_error",
    [
        ({"ok": False, "error": "typesafe needs TYPESAFE_API_KEY"}, "TYPESAFE_API_KEY"),
        (ConnectionError("socket closed"), "host could not be reached.*socket closed"),
    ],
)
def test_a_broker_failure_is_raised_as_a_provider_error(host_answer, expected_error):
    with pytest.raises(DecisionProviderError, match=expected_error):
        send_provider_request_through_the_broker(
            BrokerClientThatAnswers(host_answer),
            decision_provider_adapter_named("typesafe"),
            typesafe_request(),
            12.0,
            decision_name="triage",
        )


def test_each_decision_is_a_policy_action_in_the_decision_and_model_groups():
    action_declaration = policy_action_declaration_for(triage_declaration())

    assert action_declaration.name == "triage"
    assert tuple(action_declaration.action_groups) == ("Decision", "Model")
    recorded_questions = action_declaration.output_json_schema["properties"]
    assert sorted(recorded_questions) == ["queue", "urgency", "wants_refund"]
    assert "verdict" not in recorded_questions["queue"]["properties"]
    assert sorted(recorded_questions["urgency"]["properties"]) == [
        "confidence",
        "level",
        "score",
        "verdict",
    ]


def test_policy_records_the_answers_and_never_the_evidence():
    declaration = triage_declaration()
    evidence_text = "My card number is 4111 1111 1111 1111 and I want a refund."
    triage = DecisionPrimitive(
        declaration,
        send_provider_request=lambda provider_adapter, http_request, timeout: JEV_RESPONSE,
    )

    answers = triage.ask(evidence_text)
    recorded_input = policy_input_arguments_for(declaration, 3)
    recorded_output = policy_output_values_for(declaration, answers)

    assert recorded_input == {"provider": "typesafe", "model": "jev-1.14.0", "question_count": 3}
    assert recorded_output["wants_refund"] == {"probability": 0.98, "verdict": "yes"}
    assert recorded_output["queue"]["choice"] == "billing"
    assert recorded_output["urgency"]["level"] == "high"
    assert "4111" not in repr(recorded_input) + repr(recorded_output)
