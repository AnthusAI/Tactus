import pytest

from tactus.decisions.answers import (
    DecisionAnswerError,
    answer_with_declared_verdict,
    complete_answer_from_mocked_value,
    name_of_the_level_nearest_to,
    refused_answer,
    yes_no_answer,
)
from tests.decisions.recorded_provider_responses import triage_declaration

QUEUE, URGENCY, WANTS_REFUND = triage_declaration().questions


@pytest.mark.parametrize(
    "score, expected_level",
    [(0, "low"), (0.49, "low"), (0.5, "medium"), (1.4, "medium"), (1.5, "high"), (9, "high")],
)
def test_level_is_the_nearest_declared_level(score, expected_level):
    assert name_of_the_level_nearest_to(URGENCY, score) == expected_level


@pytest.mark.parametrize(
    "probability, expected_verdict", [(0.7, "yes"), (0.69, "unsure"), (0.31, "unsure"), (0.3, "no")]
)
def test_yes_no_verdict_follows_the_declared_thresholds(probability, expected_verdict):
    answer = answer_with_declared_verdict(WANTS_REFUND, yes_no_answer(probability))
    assert answer["verdict"] == expected_verdict


def test_no_thresholds_means_no_verdict():
    answer = complete_answer_from_mocked_value("triage", QUEUE, "billing")
    assert "verdict" not in answer_with_declared_verdict(QUEUE, answer)


def test_confidence_below_the_floor_is_unsure_and_otherwise_the_level():
    confident_answer = complete_answer_from_mocked_value("triage", URGENCY, "high")
    assert answer_with_declared_verdict(URGENCY, confident_answer)["verdict"] == "high"
    hesitant_answer = complete_answer_from_mocked_value(
        "triage", URGENCY, {"score": 1.4, "confidence": 0.2}
    )
    assert answer_with_declared_verdict(URGENCY, hesitant_answer)["verdict"] == "unsure"


def test_a_refused_answer_is_unsure_when_thresholds_are_declared():
    assert answer_with_declared_verdict(WANTS_REFUND, refused_answer(WANTS_REFUND)) == {
        "type": "yes_no",
        "refused": True,
        "verdict": "unsure",
    }
    assert "verdict" not in answer_with_declared_verdict(QUEUE, refused_answer(QUEUE))


def test_mocked_short_forms_are_completed():
    assert complete_answer_from_mocked_value("triage", WANTS_REFUND, 0.93) == {
        "type": "yes_no",
        "probability": 0.93,
    }
    assert complete_answer_from_mocked_value("triage", WANTS_REFUND, True)["probability"] == 1.0
    assert complete_answer_from_mocked_value("triage", QUEUE, "sales") == {
        "type": "choice",
        "choice": "sales",
        "confidence": 1.0,
        "probabilities": {"billing": 0.0, "sales": 1.0, "technical": 0.0},
    }
    assert complete_answer_from_mocked_value("triage", URGENCY, 1.25) == {
        "type": "score",
        "score": 1.25,
        "level": "medium",
        "confidence": 1.0,
        "probabilities": {"low": 0.0, "medium": 0.75, "high": 0.25},
    }


def test_mocked_full_tables_are_completed():
    assert complete_answer_from_mocked_value(
        "triage", QUEUE, {"probabilities": {"billing": 0.6, "sales": 0.4}, "confidence": 0.3}
    ) == {
        "type": "choice",
        "choice": "billing",
        "confidence": 0.3,
        "probabilities": {"billing": 0.6, "sales": 0.4, "technical": 0.0},
    }
    assert complete_answer_from_mocked_value("triage", URGENCY, {"level": "low"})["score"] == 0.0
    assert complete_answer_from_mocked_value("triage", QUEUE, {"refused": True}) == {
        "type": "choice",
        "refused": True,
    }
    assert complete_answer_from_mocked_value("triage", WANTS_REFUND, {"probability": 0.1}) == {
        "type": "yes_no",
        "probability": 0.1,
    }


@pytest.mark.parametrize(
    "question, mocked_value, expected_message",
    [
        (WANTS_REFUND, 1.5, "probability from 0 to 1"),
        (WANTS_REFUND, "maybe", "probability from 0 to 1"),
        (WANTS_REFUND, {"confidence": 1}, "needs 'probability'"),
        (QUEUE, "returns", "'returns' is not a declared option"),
        (QUEUE, {"confidence": 1}, "needs 'choice'"),
        (QUEUE, {"probabilities": {"returns": 1}}, "not a declared option"),
        (URGENCY, "critical", "'critical' is not a declared level"),
        (URGENCY, 7, "number from 0 to 2"),
        (URGENCY, {"confidence": 1}, "needs 'score' or 'level'"),
    ],
)
def test_a_mock_that_cannot_be_an_answer_names_the_problem(
    question, mocked_value, expected_message
):
    with pytest.raises(DecisionAnswerError, match=expected_message):
        complete_answer_from_mocked_value("triage", question, mocked_value)
