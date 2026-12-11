from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Sequence

from tactus.decisions.evidence import DecisionEvidence
from tactus.decisions.question_definitions import DecisionQuestion


class DecisionProviderError(RuntimeError):
    pass


@dataclass(frozen=True)
class ProviderHttpRequest:
    url: str
    json_body: Mapping[str, Any]
    headers_besides_authorization: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ProviderResponse:
    answers_by_question_name: Mapping[str, Mapping[str, Any]]
    model_that_answered: Optional[str]
    input_tokens: int
    output_tokens: int
    cached_input_tokens: int = 0


class DecisionProviderAdapter:
    provider_name: str
    api_key_environment_variable: str
    supported_question_types: frozenset[str]
    maximum_questions_per_request: Optional[int]
    provider_options_passed_through: frozenset[str] = frozenset()
    request_url: str
    header_names_the_adapter_may_send: frozenset[str] = frozenset()

    def http_request_for(
        self,
        *,
        model: str,
        evidence: DecisionEvidence,
        questions: Sequence[DecisionQuestion],
        provider_options: Mapping[str, Any],
    ) -> ProviderHttpRequest:
        raise NotImplementedError

    def response_from(
        self, questions: Sequence[DecisionQuestion], response_body: Any
    ) -> ProviderResponse:
        raise NotImplementedError

    def _require_an_answer_for_every_question(
        self,
        questions: Sequence[DecisionQuestion],
        answers_by_question_name: Mapping[str, Any],
    ) -> None:
        unanswered_question_names = [
            question.name
            for question in questions
            if question.name not in answers_by_question_name
        ]
        if unanswered_question_names:
            raise DecisionProviderError(
                f"{self.provider_name} returned no answer for question "
                f"'{unanswered_question_names[0]}'"
            )
