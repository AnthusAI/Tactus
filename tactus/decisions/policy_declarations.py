"""
How a `Decision` appears to policy: one action per decision, named after it,
whose response records what each declared question answered.

Rules match history by equal values, so the recorded verdict, choice and level
are the fields rules normally use. Evidence is never recorded.
"""

from __future__ import annotations

from typing import Any, Mapping

from tactus.decisions.decision_declaration import DecisionDeclaration
from tactus.decisions.question_definitions import (
    CHOICE_QUESTION_TYPE,
    SCORE_QUESTION_TYPE,
    YES_NO_QUESTION_TYPE,
    DecisionQuestion,
)
from tactus.policy.vocabulary import (
    DECISION_ACTION_GROUP,
    MODEL_ACTION_GROUP,
    PolicyToolDeclaration,
)

POLICY_DECIMAL_PLACES = 4
VERDICT_FIELD = "verdict"
STRING_FIELD = {"type": "string"}
NUMBER_FIELD = {"type": "number"}

RECORDED_FIELDS_FOR_QUESTION_TYPE = {
    YES_NO_QUESTION_TYPE: {"probability": NUMBER_FIELD, "verdict": STRING_FIELD},
    CHOICE_QUESTION_TYPE: {
        "choice": STRING_FIELD,
        "confidence": NUMBER_FIELD,
        "verdict": STRING_FIELD,
    },
    SCORE_QUESTION_TYPE: {
        "score": NUMBER_FIELD,
        "level": STRING_FIELD,
        "confidence": NUMBER_FIELD,
        "verdict": STRING_FIELD,
    },
}


def policy_action_declaration_for(decision: DecisionDeclaration) -> PolicyToolDeclaration:
    return PolicyToolDeclaration(
        name=decision.name,
        input_json_schema={
            "properties": {
                "provider": STRING_FIELD,
                "model": STRING_FIELD,
                "question_count": {"type": "integer"},
            }
        },
        action_groups=(DECISION_ACTION_GROUP, MODEL_ACTION_GROUP),
        output_json_schema={
            "properties": {
                question.name: {
                    "type": "object",
                    "properties": _recorded_field_schemas_of(question),
                }
                for question in decision.questions
                if question.question_type in RECORDED_FIELDS_FOR_QUESTION_TYPE
            }
        },
    )


def _recorded_field_schemas_of(question: DecisionQuestion) -> dict[str, Any]:
    return {
        field_name: field_schema
        for field_name, field_schema in RECORDED_FIELDS_FOR_QUESTION_TYPE[
            question.question_type
        ].items()
        if field_name != VERDICT_FIELD or question.declares_thresholds
    }


def policy_input_arguments_for(
    decision: DecisionDeclaration, number_of_questions_asked: int
) -> dict[str, Any]:
    return {
        "provider": decision.provider,
        "model": decision.model,
        "question_count": number_of_questions_asked,
    }


def policy_output_values_for(
    decision: DecisionDeclaration, answers_by_question_name: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    return {
        question.name: _recorded_fields_of(question, answers_by_question_name[question.name])
        for question in decision.questions
        if question.question_type in RECORDED_FIELDS_FOR_QUESTION_TYPE
        and question.name in answers_by_question_name
    }


def _recorded_fields_of(question: DecisionQuestion, answer: Mapping[str, Any]) -> dict[str, Any]:
    recorded_fields: dict[str, Any] = {}
    for field_name, field_schema in RECORDED_FIELDS_FOR_QUESTION_TYPE[
        question.question_type
    ].items():
        field_value = answer.get(field_name)
        if field_value is None:
            continue
        if field_schema is NUMBER_FIELD:
            recorded_fields[field_name] = round(float(field_value), POLICY_DECIMAL_PLACES)
        else:
            recorded_fields[field_name] = str(field_value)
    return recorded_fields
