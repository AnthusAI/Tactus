"""
Typesafe's Jev, through the System One API.

Request and response shapes were confirmed with real calls to jev-1.14.0 on
2026-12-11. Reference: https://docs.typesafe.ai/api
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from tactus.decisions.answers import (
    box_answer,
    choice_answer,
    score_answer,
    yes_no_answer,
)
from tactus.decisions.evidence import DecisionEvidence
from tactus.decisions.providers.adapter import (
    DecisionProviderAdapter,
    DecisionProviderError,
    ProviderHttpRequest,
    ProviderResponse,
)
from tactus.decisions.question_definitions import (
    BOX_QUESTION_TYPE,
    CHOICE_QUESTION_TYPE,
    SCORE_QUESTION_TYPE,
    YES_NO_QUESTION_TYPE,
    DecisionQuestion,
    NamedOutcome,
)

TYPESAFE_SYSTEM_ONE_URL = "https://api.typesafe.ai/v1/systemone"
TYPESAFE_YES_NO_TYPE = "noul"
LONG_CONTEXT_HEADER = "TypeSafe-Danger-Zone-Long-Context"
LONG_CONTEXT_OPTION = "long_context"


class TypesafeSystemOneAdapter(DecisionProviderAdapter):
    provider_name = "typesafe"
    api_key_environment_variable = "TYPESAFE_API_KEY"
    supported_question_types = frozenset(
        {YES_NO_QUESTION_TYPE, CHOICE_QUESTION_TYPE, SCORE_QUESTION_TYPE}
    )
    maximum_questions_per_request = None
    provider_options_passed_through = frozenset({LONG_CONTEXT_OPTION})
    request_url = TYPESAFE_SYSTEM_ONE_URL
    header_names_the_adapter_may_send = frozenset({LONG_CONTEXT_HEADER})

    def http_request_for(
        self,
        *,
        model: str,
        evidence: DecisionEvidence,
        questions: Sequence[DecisionQuestion],
        provider_options: Mapping[str, Any],
    ) -> ProviderHttpRequest:
        headers_besides_authorization = {}
        if provider_options.get(LONG_CONTEXT_OPTION):
            headers_besides_authorization[LONG_CONTEXT_HEADER] = "true"
        return ProviderHttpRequest(
            url=TYPESAFE_SYSTEM_ONE_URL,
            json_body={
                "model": model,
                "state": self._state_for(evidence),
                "questions": {
                    question.name: self._provider_question_for(question)
                    for question in questions
                },
            },
            headers_besides_authorization=headers_besides_authorization,
        )

    def _state_for(self, evidence: DecisionEvidence) -> Any:
        if evidence.text is not None:
            return evidence.text
        if evidence.conversation is not None:
            return {
                "messages": [
                    {"from": message.role, "text": message.text}
                    for message in evidence.conversation
                ]
            }
        return evidence.named_parts

    def _provider_question_for(self, question: DecisionQuestion) -> dict[str, Any]:
        if question.question_type == YES_NO_QUESTION_TYPE:
            provider_question: dict[str, Any] = {
                "type": TYPESAFE_YES_NO_TYPE,
                "instructions": question.instructions,
            }
            if question.yes_description or question.no_description:
                provider_question["criteria"] = {
                    "true": question.yes_description or "The statement is true.",
                    "false": question.no_description or "The statement is false.",
                }
            return provider_question
        if question.question_type == CHOICE_QUESTION_TYPE:
            return {
                "type": "choice",
                "instructions": question.instructions,
                "criteria": {option.name: option.description for option in question.options},
            }
        return {
            "type": "score",
            "instructions": question.instructions,
            "criteria": [_level_criterion_text(level) for level in question.levels],
        }

    def response_from(
        self, questions: Sequence[DecisionQuestion], response_body: Any
    ) -> ProviderResponse:
        if not isinstance(response_body, Mapping) or not isinstance(
            response_body.get("answers"), Mapping
        ):
            raise DecisionProviderError("typesafe returned a response with no 'answers' object")
        provider_answers = response_body["answers"]
        self._require_an_answer_for_every_question(questions, provider_answers)
        usage = response_body.get("usage") or {}
        return ProviderResponse(
            answers_by_question_name={
                question.name: self._answer_for(question, provider_answers[question.name])
                for question in questions
            },
            model_that_answered=response_body.get("model"),
            input_tokens=int(usage.get("input_tokens") or 0),
            output_tokens=int(usage.get("output_tokens") or 0),
        )

    def _answer_for(
        self, question: DecisionQuestion, provider_answer: Mapping[str, Any]
    ) -> dict[str, Any]:
        try:
            if question.question_type == YES_NO_QUESTION_TYPE:
                return yes_no_answer(provider_answer[TYPESAFE_YES_NO_TYPE])
            if question.question_type == CHOICE_QUESTION_TYPE:
                return choice_answer(
                    question,
                    provider_answer["probabilities"],
                    provider_answer.get("confidence"),
                    chosen_option=provider_answer["choice"],
                )
            if question.question_type == SCORE_QUESTION_TYPE:
                return score_answer(
                    question,
                    provider_answer["score"],
                    {
                        int(level_position): probability
                        for level_position, probability in provider_answer[
                            "probabilities"
                        ].items()
                    },
                    provider_answer.get("confidence"),
                )
            located_box = provider_answer[BOX_QUESTION_TYPE]
            return box_answer(
                located_box["top"],
                located_box["bottom"],
                located_box["left"],
                located_box["right"],
                provider_answer.get("confidence"),
            )
        except (KeyError, TypeError, ValueError) as malformed_answer:
            raise DecisionProviderError(
                f"typesafe returned an answer for question '{question.name}' "
                f"that is missing {malformed_answer}"
            ) from malformed_answer


def _level_criterion_text(level: NamedOutcome) -> str:
    if level.description:
        return f"{level.name}: {level.description}"
    return level.name
