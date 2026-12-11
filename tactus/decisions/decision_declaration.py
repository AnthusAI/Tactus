"""
A `Decision` block as declared in a procedure file, checked against what its
provider can do when the file loads.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Sequence

from tactus.decisions.providers import (
    DECISION_PROVIDER_ADAPTERS,
    DecisionProviderAdapter,
    decision_provider_adapter_named,
)
from tactus.decisions.question_definitions import (
    BOX_QUESTION_TYPE,
    DecisionDeclarationError,
    DecisionQuestion,
    decision_questions_from_definitions,
)

DECISION_CONFIGURATION_FIELDS = frozenset(
    {"name", "provider", "model", "questions", "provider_options", "timeout_seconds"}
)
DEFAULT_TIMEOUT_SECONDS = 30.0


@dataclass(frozen=True)
class DecisionDeclaration:
    name: str
    provider: str
    model: str
    questions: tuple[DecisionQuestion, ...]
    provider_options: Mapping[str, Any] = field(default_factory=dict)
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    warnings: tuple[str, ...] = ()

    @property
    def provider_adapter(self) -> DecisionProviderAdapter:
        return decision_provider_adapter_named(self.provider)

    @property
    def question_names(self) -> tuple[str, ...]:
        return tuple(question.name for question in self.questions)


def decision_declaration_from_configuration(
    decision_name: str,
    configuration: Any,
    *,
    default_provider: Optional[str] = None,
    default_model: Optional[str] = None,
) -> DecisionDeclaration:
    if not isinstance(configuration, Mapping):
        raise DecisionDeclarationError(
            f"Decision '{decision_name}' requires a configuration table with 'questions'"
        )
    undeclared_field_names = sorted(
        str(field_name)
        for field_name in configuration
        if field_name not in DECISION_CONFIGURATION_FIELDS
    )
    if undeclared_field_names:
        raise DecisionDeclarationError(
            f"Decision '{decision_name}' does not take '{undeclared_field_names[0]}'; "
            f"it takes {', '.join(sorted(DECISION_CONFIGURATION_FIELDS - {'name'}))}"
        )

    provider = configuration.get("provider") or default_provider
    model = configuration.get("model") or default_model
    if not provider or not model:
        raise DecisionDeclarationError(
            f"Decision '{decision_name}' needs a provider and a model. Set them in the "
            "block, such as provider = \"typesafe\", model = \"jev-1.14.0\", or set "
            "default_decision_provider and default_decision_model in the configuration."
        )
    if provider not in DECISION_PROVIDER_ADAPTERS:
        raise DecisionDeclarationError(
            f"Decision '{decision_name}': '{provider}' is not a decision provider; "
            f"use one of {', '.join(sorted(DECISION_PROVIDER_ADAPTERS))}"
        )
    provider_adapter = DECISION_PROVIDER_ADAPTERS[provider]

    questions = decision_questions_from_definitions(
        decision_name, configuration.get("questions")
    )
    require_that_the_provider_can_answer(decision_name, provider_adapter, questions)

    provider_options = configuration.get("provider_options") or {}
    if not isinstance(provider_options, Mapping):
        raise DecisionDeclarationError(
            f"Decision '{decision_name}': 'provider_options' must be a table"
        )
    warnings = tuple(
        f"Decision '{decision_name}': provider option '{option_name}' is not used by "
        f"provider '{provider}' and is ignored"
        for option_name in sorted(provider_options)
        if option_name not in provider_adapter.provider_options_passed_through
    )

    timeout_seconds = configuration.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
    if (
        isinstance(timeout_seconds, bool)
        or not isinstance(timeout_seconds, (int, float))
        or timeout_seconds <= 0
    ):
        raise DecisionDeclarationError(
            f"Decision '{decision_name}': 'timeout_seconds' must be a positive number"
        )

    return DecisionDeclaration(
        name=decision_name,
        provider=provider,
        model=str(model),
        questions=questions,
        provider_options=dict(provider_options),
        timeout_seconds=float(timeout_seconds),
        warnings=warnings,
    )


def require_that_the_provider_can_answer(
    decision_name: str,
    provider_adapter: DecisionProviderAdapter,
    questions: Sequence[DecisionQuestion],
) -> None:
    for question in questions:
        if question.question_type in provider_adapter.supported_question_types:
            continue
        if question.question_type == BOX_QUESTION_TYPE:
            raise DecisionDeclarationError(
                f"Decision '{decision_name}', question '{question.name}': question.box "
                "locates something in an image, and images in evidence are not available "
                "in this release of Tactus"
            )
        raise DecisionDeclarationError(
            f"Decision '{decision_name}', question '{question.name}': provider "
            f"'{provider_adapter.provider_name}' cannot answer a "
            f"{question.question_type} question"
        )
