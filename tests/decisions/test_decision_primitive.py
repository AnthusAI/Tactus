import httpx
import pytest

from tactus.decisions.answers import DecisionAnswerError
from tactus.decisions.decision_declaration import decision_declaration_from_configuration
from tactus.decisions.evidence import decision_evidence_from
from tactus.decisions.decision_primitive import DECISION_CHECKPOINT_TYPE, DecisionPrimitive
from tactus.decisions.provider_requests import send_provider_request_over_https
from tactus.decisions.providers import DecisionProviderError, decision_provider_adapter_named
from tactus.decisions.question_definitions import (
    DecisionDeclarationError,
    question_definition_from_builder_options,
)
from tests.decisions.recorded_provider_responses import (
    JEV_RESPONSE,
    OPENAI_RESPONSE,
    triage_declaration,
)

REFUND_MESSAGE = "I was charged twice and I want my money back today."


class ProviderThatRecordsEveryRequest:
    def __init__(self, response_body):
        self.response_body = response_body
        self.requests_received = []

    def __call__(self, provider_adapter, http_request, timeout_seconds):
        self.requests_received.append(http_request)
        return self.response_body


class CheckpointContextThatReplaysSavedResults:
    """Stands in for a durable run: a position that already ran returns its saved result."""

    def __init__(self):
        self.saved_results = []
        self.checkpoint_types = []
        self.next_position = 0

    def checkpoint(self, fn, checkpoint_type, source_info=None):
        self.checkpoint_types.append(checkpoint_type)
        position = self.next_position
        self.next_position += 1
        if position < len(self.saved_results):
            return self.saved_results[position]
        result = fn()
        self.saved_results.append(result)
        return result

    def start_the_run_again_from_the_top(self):
        self.next_position = 0


class MockManagerWithOneAnswer:
    def __init__(self, mocked_values):
        self.mocked_values = mocked_values
        self.recorded_calls = []
        self.arguments_seen = []

    def get_mock_response(self, name, arguments):
        self.arguments_seen.append((name, arguments))
        return self.mocked_values

    def record_call(self, name, arguments, result):
        self.recorded_calls.append((name, arguments, result))


COMPLETE_MOCKED_VALUES = {"wants_refund": 0.9, "queue": "billing", "urgency": "high"}


def test_asking_jev_returns_one_answer_per_question_with_declared_verdicts():
    provider = ProviderThatRecordsEveryRequest(JEV_RESPONSE)
    triage = DecisionPrimitive(triage_declaration(), send_provider_request=provider)

    answers = triage.ask(REFUND_MESSAGE)

    assert sorted(answers) == ["queue", "urgency", "wants_refund"]
    assert answers["wants_refund"]["verdict"] == "yes"
    assert answers["queue"]["choice"] == "billing"
    assert answers["urgency"]["level"] == "high"
    assert len(provider.requests_received) == 1
    assert triage.number_of_times_asked == 1


def test_the_same_procedure_gets_the_same_answer_fields_from_both_providers():
    from_jev = DecisionPrimitive(
        triage_declaration(), send_provider_request=ProviderThatRecordsEveryRequest(JEV_RESPONSE)
    ).ask(REFUND_MESSAGE)
    from_openai = DecisionPrimitive(
        triage_declaration("openai", "gpt-6-luna"),
        send_provider_request=ProviderThatRecordsEveryRequest(OPENAI_RESPONSE),
    ).ask(REFUND_MESSAGE)

    for question_name in ("wants_refund", "queue", "urgency"):
        assert sorted(from_jev[question_name]) == sorted(from_openai[question_name])
    assert from_jev["queue"]["choice"] == from_openai["queue"]["choice"]
    assert from_jev["urgency"]["level"] == from_openai["urgency"]["level"]


def test_last_call_facts_report_provider_model_usage_and_question_count():
    triage = DecisionPrimitive(
        triage_declaration("typesafe", "jev-latest"),
        send_provider_request=ProviderThatRecordsEveryRequest(JEV_RESPONSE),
    )

    triage.ask(REFUND_MESSAGE)

    facts = triage.facts_about_the_last_call
    assert facts["provider"] == "typesafe"
    assert facts["model"] == "jev-1.14.0"
    assert facts["request_count"] == 1
    assert facts["question_count"] == 3
    assert facts["usage"] == {
        "input_tokens": 405,
        "output_tokens": 72,
        "cached_input_tokens": 0,
    }
    assert facts["duration_ms"] >= 0


def test_a_replayed_run_returns_the_saved_answers_without_asking_the_provider_again():
    provider = ProviderThatRecordsEveryRequest(JEV_RESPONSE)
    durable_run = CheckpointContextThatReplaysSavedResults()
    triage = DecisionPrimitive(
        triage_declaration(), execution_context=durable_run, send_provider_request=provider
    )
    answers_of_the_first_run = triage.ask(REFUND_MESSAGE)

    durable_run.start_the_run_again_from_the_top()
    triage_after_resuming = DecisionPrimitive(
        triage_declaration(), execution_context=durable_run, send_provider_request=provider
    )
    answers_of_the_replay = triage_after_resuming.ask(REFUND_MESSAGE)

    assert answers_of_the_replay == answers_of_the_first_run
    assert len(provider.requests_received) == 1
    assert durable_run.checkpoint_types == [DECISION_CHECKPOINT_TYPE, DECISION_CHECKPOINT_TYPE]
    assert triage_after_resuming.facts_about_the_last_call["model"] == "jev-1.14.0"


def test_the_checkpoint_holds_answers_and_call_facts_but_never_the_evidence():
    durable_run = CheckpointContextThatReplaysSavedResults()
    triage = DecisionPrimitive(
        triage_declaration(),
        execution_context=durable_run,
        send_provider_request=ProviderThatRecordsEveryRequest(JEV_RESPONSE),
    )

    triage.ask(REFUND_MESSAGE)

    assert sorted(durable_run.saved_results[0]) == ["answers", "call"]
    assert REFUND_MESSAGE not in repr(durable_run.saved_results[0])


def test_more_questions_than_one_request_holds_are_split_and_merged():
    question_count = 401
    declaration = decision_declaration_from_configuration(
        "wide_check",
        {
            "provider": "openai",
            "model": "gpt-6-luna",
            "questions": {
                f"check_{position:03d}": question_definition_from_builder_options(
                    "yes_no", {1: f"Statement {position} holds."}
                )
                for position in range(question_count)
            },
        },
    )
    requests_received = []

    def provider_that_answers_whatever_is_asked(provider_adapter, http_request, timeout_seconds):
        requests_received.append(http_request)
        return {
            "model": "gpt-6-luna",
            "answers": [
                {"type": "predicate", "name": asked["name"], "probability": 0.75}
                for asked in http_request.json_body["questions"]
            ],
            "usage": {"input_tokens": 10, "output_tokens": 0},
        }

    wide_check = DecisionPrimitive(
        declaration, send_provider_request=provider_that_answers_whatever_is_asked
    )

    answers = wide_check.ask("Some evidence.")

    assert len(answers) == question_count
    assert [len(request.json_body["questions"]) for request in requests_received] == [400, 1]
    assert wide_check.facts_about_the_last_call["request_count"] == 2
    assert wide_check.facts_about_the_last_call["usage"]["input_tokens"] == 20


def test_a_call_can_add_questions_and_templates_are_resolved_in_instructions():
    provider = ProviderThatRecordsEveryRequest(
        {
            **JEV_RESPONSE,
            "answers": {
                **JEV_RESPONSE["answers"],
                "mentions_product": {"type": "noul", "noul": 0.2},
            },
        }
    )
    triage = DecisionPrimitive(
        triage_declaration(),
        send_provider_request=provider,
        resolve_template=lambda text: text.replace("{input.product}", "Papyrus"),
    )

    answers = triage.ask(
        REFUND_MESSAGE,
        {
            "questions": {
                "mentions_product": question_definition_from_builder_options(
                    "yes_no", {1: "The message mentions {input.product}."}
                )
            }
        },
    )

    assert answers["mentions_product"]["probability"] == 0.2
    sent_questions = provider.requests_received[0].json_body["questions"]
    assert "Papyrus" in sent_questions["mentions_product"]["instructions"]


def test_a_call_cannot_redeclare_a_question_or_take_unknown_options():
    triage = DecisionPrimitive(
        triage_declaration(), send_provider_request=ProviderThatRecordsEveryRequest(JEV_RESPONSE)
    )

    with pytest.raises(DecisionDeclarationError, match="already declares"):
        triage.ask(
            REFUND_MESSAGE,
            {
                "questions": {
                    "queue": question_definition_from_builder_options("yes_no", {1: "Anything."})
                }
            },
        )
    with pytest.raises(DecisionDeclarationError, match="does not take 'model'"):
        triage.ask(REFUND_MESSAGE, {"model": "another"})


def test_a_mock_answers_without_contacting_the_provider():
    provider = ProviderThatRecordsEveryRequest(JEV_RESPONSE)
    mock_manager = MockManagerWithOneAnswer(COMPLETE_MOCKED_VALUES)
    triage = DecisionPrimitive(
        triage_declaration(), mock_manager=mock_manager, send_provider_request=provider
    )

    answers = triage.ask(REFUND_MESSAGE)

    assert provider.requests_received == []
    assert answers["wants_refund"]["verdict"] == "yes"
    assert answers["urgency"]["score"] == 2
    assert triage.facts_about_the_last_call["model"] == "mock"
    assert triage.facts_about_the_last_call["request_count"] == 0
    assert mock_manager.arguments_seen == [("triage", {"evidence": REFUND_MESSAGE})]
    assert len(mock_manager.recorded_calls) == 1


def test_answers_given_by_a_scenario_override_the_mock_for_those_questions():
    triage = DecisionPrimitive(
        triage_declaration(),
        mock_manager=MockManagerWithOneAnswer(COMPLETE_MOCKED_VALUES),
        answers_given_by_the_scenario=lambda: {"queue": "technical"},
    )

    answers = triage.ask(REFUND_MESSAGE)

    assert answers["queue"]["choice"] == "technical"
    assert answers["urgency"]["level"] == "high"


def test_a_mock_must_answer_every_question_and_only_declared_questions():
    with pytest.raises(DecisionAnswerError, match="no answer for question 'urgency'"):
        DecisionPrimitive(
            triage_declaration(),
            mock_manager=MockManagerWithOneAnswer({"wants_refund": 0.9, "queue": "billing"}),
        ).ask(REFUND_MESSAGE)
    with pytest.raises(DecisionAnswerError, match="not one of its questions"):
        DecisionPrimitive(
            triage_declaration(),
            mock_manager=MockManagerWithOneAnswer({**COMPLETE_MOCKED_VALUES, "mood": 0.5}),
        ).ask(REFUND_MESSAGE)


def test_mock_mode_never_contacts_a_provider_for_an_unmocked_decision(monkeypatch):
    monkeypatch.setenv("TACTUS_MOCK_MODE", "1")
    provider = ProviderThatRecordsEveryRequest(JEV_RESPONSE)
    triage = DecisionPrimitive(
        triage_declaration(),
        mock_manager=MockManagerWithOneAnswer(None),
        send_provider_request=provider,
    )

    with pytest.raises(DecisionAnswerError, match="has no mock"):
        triage.ask(REFUND_MESSAGE)
    assert provider.requests_received == []


class HttpClientThatFollowsAScript:
    def __init__(self, scripted_outcomes, posts_received):
        self.scripted_outcomes = scripted_outcomes
        self.posts_received = posts_received

    def __enter__(self):
        return self

    def __exit__(self, *exception_details):
        return False

    def post(self, url, json, headers):
        self.posts_received.append({"url": url, "json": json, "headers": headers})
        outcome = self.scripted_outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def http_client_factory_following(scripted_outcomes, posts_received):
    return lambda timeout: HttpClientThatFollowsAScript(scripted_outcomes, posts_received)


def jev_http_request():
    declaration = triage_declaration()
    return declaration.provider_adapter, declaration.provider_adapter.http_request_for(
        model=declaration.model,
        evidence=decision_evidence_from(REFUND_MESSAGE),
        questions=declaration.questions,
        provider_options=declaration.provider_options,
    )


def test_a_request_without_the_provider_key_names_the_variable_to_set(monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    provider_adapter, http_request = jev_http_request()

    with pytest.raises(DecisionProviderError, match="TYPESAFE_API_KEY"):
        send_provider_request_over_https(
            provider_adapter, http_request, 5.0, decision_name="triage"
        )


def test_a_request_that_got_no_answer_is_tried_again(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "key-for-this-test")
    provider_adapter, http_request = jev_http_request()
    posts_received = []
    scripted_outcomes = [
        httpx.ConnectError("connection refused"),
        httpx.Response(200, json=JEV_RESPONSE),
    ]

    response_body = send_provider_request_over_https(
        provider_adapter,
        http_request,
        5.0,
        http_client_factory=http_client_factory_following(scripted_outcomes, posts_received),
    )

    assert response_body == JEV_RESPONSE
    assert len(posts_received) == 2
    assert posts_received[0]["url"] == "https://api.typesafe.ai/v1/systemone"
    assert posts_received[0]["headers"]["Authorization"] == "Bearer key-for-this-test"


def test_a_provider_that_never_answers_fails_after_three_attempts(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "key-for-this-test")
    provider_adapter, http_request = jev_http_request()
    posts_received = []

    with pytest.raises(DecisionProviderError, match="after 3 attempts"):
        send_provider_request_over_https(
            provider_adapter,
            http_request,
            5.0,
            http_client_factory=http_client_factory_following(
                [httpx.ReadTimeout("timed out")] * 3, posts_received
            ),
        )
    assert len(posts_received) == 3


def test_a_rejected_request_is_raised_at_once_with_the_provider_detail(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "key-for-this-test")
    provider_adapter = decision_provider_adapter_named("openai")
    _, http_request = jev_http_request()
    posts_received = []

    with pytest.raises(DecisionProviderError, match="HTTP 400: .*unknown question type"):
        send_provider_request_over_https(
            provider_adapter,
            http_request,
            5.0,
            http_client_factory=http_client_factory_following(
                [httpx.Response(400, text='{"error":"unknown question type"}')], posts_received
            ),
        )
    assert len(posts_received) == 1
