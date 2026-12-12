"""
OpenAI's Decisions API.

Request and response shapes were confirmed with a real call to gpt-6-luna on
2026-12-11. Reference: https://developers.openai.com/api/docs/guides/decisions
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from tactus.decisions.answers import (
    choice_answer,
    refused_answer,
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
    CHOICE_QUESTION_TYPE,
    SCORE_QUESTION_TYPE,
    YES_NO_QUESTION_TYPE,
    DecisionQuestion,
)

OPENAI_DECISIONS_URL = "https://api.openai.com/v1/decisions"
OPENAI_YES_NO_TYPE = "predicate"
OPENAI_REFUSAL_TYPE = "refusal"
ROLES_OPENAI_ACCEPTS_AS_TEXT_MESSAGES = frozenset({"user", "assistant", "system", "developer"})


class OpenAIDecisionsAdapter(DecisionProviderAdapter):
    provider_name = "openai"
    api_key_environment_variable = "OPENAI_API_KEY"
    supported_question_types = frozenset(
        {YES_NO_QUESTION_TYPE, CHOICE_QUESTION_TYPE, SCORE_QUESTION_TYPE}
    )
    maximum_questions_per_request = 400
    provider_options_passed_through = frozenset({"prompt_cache_key", "prompt_cache_options"})
    request_url = OPENAI_DECISIONS_URL

    def http_request_for(
        self,
        *,
        model: str,
        evidence: DecisionEvidence,
        questions: Sequence[DecisionQuestion],
        provider_options: Mapping[str, Any],
    ) -> ProviderHttpRequest:
        json_body: dict[str, Any] = {
            "model": model,
            "input": self._input_for(evidence),
            "questions": [self._provider_question_for(question) for question in questions],
        }
        for option_name in sorted(self.provider_options_passed_through):
            if option_name in provider_options:
                json_body[option_name] = provider_options[option_name]
        return ProviderHttpRequest(url=OPENAI_DECISIONS_URL, json_body=json_body)

    def _input_for(self, evidence: DecisionEvidence) -> Any:
        if evidence.text is not None:
            return evidence.text
        if evidence.conversation is not None:
            return [
                (
                    {"role": message.role, "content": message.text}
                    if message.role in ROLES_OPENAI_ACCEPTS_AS_TEXT_MESSAGES
                    else {"role": "user", "content": f"{message.role}: {message.text}"}
                )
                for message in evidence.conversation
            ]
        return [
            {
                "role": "user",
                "content": [{"type": "input_json", "data": evidence.named_parts}],
            }
        ]

    def _provider_question_for(self, question: DecisionQuestion) -> dict[str, Any]:
        if question.question_type == YES_NO_QUESTION_TYPE:
            instructions = question.instructions
            if question.yes_description:
                instructions += f"\n\nThe answer is yes when: {question.yes_description}"
            if question.no_description:
                instructions += f"\n\nThe answer is no when: {question.no_description}"
            return {
                "type": OPENAI_YES_NO_TYPE,
                "name": question.name,
                "instructions": instructions,
            }
        if question.question_type == CHOICE_QUESTION_TYPE:
            return {
                "type": "choice",
                "name": question.name,
                "instructions": question.instructions,
                "choices": [
                    _without_absent_description({"value": option.name}, option.description)
                    for option in question.options
                ],
            }
        return {
            "type": "score",
            "name": question.name,
            "instructions": question.instructions,
            "levels": [
                _without_absent_description({"label": level.name}, level.description)
                for level in question.levels
            ],
        }

    def response_from(
        self, questions: Sequence[DecisionQuestion], response_body: Any
    ) -> ProviderResponse:
        if not isinstance(response_body, Mapping) or not isinstance(
            response_body.get("answers"), list
        ):
            raise DecisionProviderError("openai returned a response with no 'answers' list")
        provider_answers = {
            provider_answer.get("name"): provider_answer
            for provider_answer in response_body["answers"]
            if isinstance(provider_answer, Mapping)
        }
        self._require_an_answer_for_every_question(questions, provider_answers)
        usage = response_body.get("usage") or {}
        input_token_details = usage.get("input_tokens_details") or {}
        return ProviderResponse(
            answers_by_question_name={
                question.name: self._answer_for(question, provider_answers[question.name])
                for question in questions
            },
            model_that_answered=response_body.get("model"),
            input_tokens=int(usage.get("input_tokens") or 0),
            output_tokens=int(usage.get("output_tokens") or 0),
            cached_input_tokens=int(input_token_details.get("cached_tokens") or 0),
        )

    def _answer_for(
        self, question: DecisionQuestion, provider_answer: Mapping[str, Any]
    ) -> dict[str, Any]:
        if provider_answer.get("type") == OPENAI_REFUSAL_TYPE:
            return refused_answer(question)
        try:
            if question.question_type == YES_NO_QUESTION_TYPE:
                return yes_no_answer(provider_answer["probability"])
            if question.question_type == CHOICE_QUESTION_TYPE:
                return choice_answer(
                    question,
                    {
                        option_probability["value"]: option_probability["probability"]
                        for option_probability in provider_answer["probabilities"]
                    },
                    provider_answer.get("confidence"),
                    chosen_option=provider_answer["choice"],
                )
            return score_answer(
                question,
                provider_answer["score"],
                {
                    int(level_probability["value"]): level_probability["probability"]
                    for level_probability in provider_answer["probabilities"]
                },
                provider_answer.get("confidence"),
            )
        except (KeyError, TypeError, ValueError) as malformed_answer:
            raise DecisionProviderError(
                f"openai returned an answer for question '{question.name}' "
                f"that is missing {malformed_answer}"
            ) from malformed_answer


def _without_absent_description(
    provider_outcome: dict[str, Any], description: Any
) -> dict[str, Any]:
    if description:
        provider_outcome["description"] = description
    return provider_outcome
