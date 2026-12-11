import pytest

from tactus.decisions.evidence import DecisionEvidenceError, decision_evidence_from
from tactus.decisions.providers import (
    DecisionProviderError,
    decision_provider_adapter_named,
)
from tests.decisions.recorded_provider_responses import (
    JEV_RESPONSE,
    OPENAI_RESPONSE,
    triage_declaration,
)

MESSAGE = "Customer: I was charged twice for order 1182."
CONVERSATION = [
    {"role": "user", "content": "I was charged twice."},
    {"role": "assistant", "content": "I will refund one charge today."},
    {"role": "tool", "content": {"refund_id": 7}},
]


def request_body(provider, evidence_value, provider_options=None):
    declaration = triage_declaration(provider, "model-name")
    return declaration.provider_adapter.http_request_for(
        model=declaration.model,
        evidence=decision_evidence_from(evidence_value),
        questions=declaration.questions,
        provider_options=provider_options or {},
    )


def test_typesafe_request_uses_state_and_a_question_map():
    http_request = request_body("typesafe", MESSAGE)
    assert http_request.url == "https://api.typesafe.ai/v1/systemone"
    assert http_request.json_body == {
        "model": "model-name",
        "state": MESSAGE,
        "questions": {
            "queue": {
                "type": "choice",
                "instructions": "Which queue should handle this message?",
                "criteria": {
                    "billing": "Charges, refunds, invoices",
                    "sales": None,
                    "technical": "Product not working",
                },
            },
            "urgency": {
                "type": "score",
                "instructions": "How urgent is this message?",
                "criteria": ["low", "medium", "high: Threatens to leave or has a deadline"],
            },
            "wants_refund": {
                "type": "noul",
                "instructions": "The customer is asking for a refund.",
                "criteria": {
                    "true": "They ask for money back",
                    "false": "They only ask why they were charged",
                },
            },
        },
    }


def test_openai_request_uses_input_and_a_question_list():
    http_request = request_body("openai", MESSAGE, {"prompt_cache_key": "triage-v1"})
    assert http_request.url == "https://api.openai.com/v1/decisions"
    assert http_request.json_body["input"] == MESSAGE
    assert http_request.json_body["prompt_cache_key"] == "triage-v1"
    assert http_request.json_body["questions"] == [
        {
            "type": "choice",
            "name": "queue",
            "instructions": "Which queue should handle this message?",
            "choices": [
                {"value": "billing", "description": "Charges, refunds, invoices"},
                {"value": "sales"},
                {"value": "technical", "description": "Product not working"},
            ],
        },
        {
            "type": "score",
            "name": "urgency",
            "instructions": "How urgent is this message?",
            "levels": [
                {"label": "low"},
                {"label": "medium"},
                {"label": "high", "description": "Threatens to leave or has a deadline"},
            ],
        },
        {
            "type": "predicate",
            "name": "wants_refund",
            "instructions": (
                "The customer is asking for a refund.\n\n"
                "The answer is yes when: They ask for money back\n\n"
                "The answer is no when: They only ask why they were charged"
            ),
        },
    ]


def test_named_parts_and_conversations_reach_each_provider_in_its_own_form():
    named_parts = {"message": "hi", "orders": [1182.0, 1190]}
    assert request_body("typesafe", named_parts).json_body["state"] == {
        "message": "hi",
        "orders": [1182, 1190],
    }
    assert request_body("openai", named_parts).json_body["input"] == [
        {
            "role": "user",
            "content": [{"type": "input_json", "data": {"message": "hi", "orders": [1182, 1190]}}],
        }
    ]
    assert request_body("typesafe", CONVERSATION).json_body["state"] == {
        "messages": [
            {"from": "user", "text": "I was charged twice."},
            {"from": "assistant", "text": "I will refund one charge today."},
            {"from": "tool", "text": '{"refund_id": 7}'},
        ]
    }
    assert request_body("openai", CONVERSATION).json_body["input"] == [
        {"role": "user", "content": "I was charged twice."},
        {"role": "assistant", "content": "I will refund one charge today."},
        {"role": "user", "content": 'tool: {"refund_id": 7}'},
    ]


def test_typesafe_long_context_is_an_opt_in_header():
    assert request_body("typesafe", MESSAGE).headers_besides_authorization == {}
    assert request_body(
        "typesafe", MESSAGE, {"long_context": True}
    ).headers_besides_authorization == {"TypeSafe-Danger-Zone-Long-Context": "true"}


@pytest.mark.parametrize("empty_evidence", ["", "   ", None, {}, [], 7])
def test_empty_evidence_is_refused(empty_evidence):
    with pytest.raises(DecisionEvidenceError):
        decision_evidence_from(empty_evidence)


def test_evidence_as_one_text_for_mock_conditions():
    assert decision_evidence_from(MESSAGE).as_one_text() == MESSAGE
    assert decision_evidence_from({"b": 1, "a": "x"}).as_one_text() == '{"a": "x", "b": 1}'
    assert (
        decision_evidence_from(CONVERSATION)
        .as_one_text()
        .startswith("user: I was charged twice.\nassistant:")
    )


EXPECTED_ANSWERS = {
    "queue": {
        "type": "choice",
        "choice": "billing",
        "confidence": 1.0,
        "probabilities": {"billing": 1.0, "sales": 0.0, "technical": 0.0},
    },
    "urgency": {
        "type": "score",
        "score": 2.0,
        "level": "high",
        "confidence": 1.0,
        "probabilities": {"low": 0.0, "medium": 0.0, "high": 1.0},
    },
}


@pytest.mark.parametrize(
    "provider, recorded_response, expected_probability, expected_tokens",
    [
        ("typesafe", JEV_RESPONSE, 0.98, (405, 72)),
        ("openai", OPENAI_RESPONSE, 1.0, (413, 0)),
    ],
)
def test_both_providers_give_the_same_answer_tables(
    provider, recorded_response, expected_probability, expected_tokens
):
    declaration = triage_declaration(provider, "model-name")
    provider_response = declaration.provider_adapter.response_from(
        declaration.questions, recorded_response
    )
    assert provider_response.answers_by_question_name == {
        **EXPECTED_ANSWERS,
        "wants_refund": {"type": "yes_no", "probability": expected_probability},
    }
    assert provider_response.model_that_answered == recorded_response["model"]
    assert (provider_response.input_tokens, provider_response.output_tokens) == expected_tokens


def test_an_openai_refusal_is_a_refused_answer():
    declaration = triage_declaration("openai", "gpt-6-luna")
    response_with_a_refusal = {
        **OPENAI_RESPONSE,
        "answers": [{"type": "refusal", "name": "queue"}, *OPENAI_RESPONSE["answers"][0:1]]
        + OPENAI_RESPONSE["answers"][2:],
    }
    provider_response = declaration.provider_adapter.response_from(
        declaration.questions, response_with_a_refusal
    )
    assert provider_response.answers_by_question_name["queue"] == {
        "type": "choice",
        "refused": True,
    }


@pytest.mark.parametrize(
    "provider, malformed_response, expected_message",
    [
        ("typesafe", {"oops": 1}, "no 'answers' object"),
        ("typesafe", {"answers": {}}, "no answer for question 'queue'"),
        (
            "typesafe",
            {"answers": {**JEV_RESPONSE["answers"], "queue": {"type": "choice"}}},
            "answer for question 'queue' that is missing",
        ),
        ("openai", {"answers": {}}, "no 'answers' list"),
        ("openai", {"answers": []}, "no answer for question 'queue'"),
        (
            "openai",
            {"answers": [{"name": "queue"}, *OPENAI_RESPONSE["answers"]]},
            None,
        ),
        (
            "openai",
            {
                "answers": [
                    {"name": "wants_refund", "type": "predicate"},
                    *OPENAI_RESPONSE["answers"][1:],
                ]
            },
            "answer for question 'wants_refund' that is missing",
        ),
    ],
)
def test_malformed_provider_responses_are_reported(provider, malformed_response, expected_message):
    declaration = triage_declaration(provider, "model-name")
    if expected_message is None:
        declaration.provider_adapter.response_from(declaration.questions, malformed_response)
        return
    with pytest.raises(DecisionProviderError, match=expected_message):
        declaration.provider_adapter.response_from(declaration.questions, malformed_response)


def test_an_unknown_provider_names_the_known_ones():
    with pytest.raises(DecisionProviderError, match="use one of openai, typesafe"):
        decision_provider_adapter_named("acme")
