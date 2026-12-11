"""
Real calls to both decision providers.

These run only where the provider keys are set (TYPESAFE_API_KEY and
OPENAI_API_KEY) and are selected with `-m integration`. They check that every
evidence shape and every question type the adapters send is accepted by the
real services, and that both providers give the same answer fields.
"""

import os
from pathlib import Path

import pytest

from tactus.adapters.file_storage import FileStorage
from tactus.core import TactusRuntime
from tactus.decisions.decision_declaration import decision_declaration_from_configuration
from tactus.decisions.decision_primitive import DecisionPrimitive
from tactus.decisions.question_definitions import question_definition_from_builder_options
from tests.decisions.recorded_provider_responses import triage_configuration
from tests.decisions.test_decisions_in_procedures import TRIAGE_PROCEDURE

REAL_PROVIDERS = [
    pytest.param("typesafe", "jev-latest", "TYPESAFE_API_KEY", id="typesafe"),
    pytest.param("openai", "gpt-6-luna", "OPENAI_API_KEY", id="openai"),
]
REFUND_MESSAGE = (
    "You charged my card twice for order 1041. I want the second charge refunded today "
    "or I am cancelling my account."
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.parametrize("provider, model, key", REAL_PROVIDERS),
]


def real_triage(provider: str, model: str, key: str) -> DecisionPrimitive:
    if not os.environ.get(key):
        pytest.skip(f"{key} is not set")
    return DecisionPrimitive(
        decision_declaration_from_configuration("triage", triage_configuration(provider, model))
    )


def require_complete_answers(answers: dict) -> None:
    assert sorted(answers) == ["queue", "urgency", "wants_refund"]
    assert 0.0 <= answers["wants_refund"]["probability"] <= 1.0
    assert answers["wants_refund"]["verdict"] in ("yes", "no", "unsure")
    assert answers["queue"]["choice"] in ("billing", "technical", "sales")
    assert sorted(answers["queue"]["probabilities"]) == ["billing", "sales", "technical"]
    assert answers["urgency"]["level"] in ("low", "medium", "high")
    assert 0.0 <= answers["urgency"]["score"] <= 2.0
    assert all(answer["refused"] is False for answer in answers.values())


def test_a_string_of_evidence_is_answered(provider, model, key):
    triage = real_triage(provider, model, key)

    answers = triage.ask(REFUND_MESSAGE)

    require_complete_answers(answers)
    assert answers["wants_refund"]["verdict"] == "yes"
    assert answers["queue"]["choice"] == "billing"
    assert answers["urgency"]["level"] == "high"
    facts = triage.facts_about_the_last_call
    assert facts["request_count"] == 1
    assert facts["usage"]["input_tokens"] > 0
    assert facts["model"]


def test_a_table_of_named_parts_is_answered(provider, model, key):
    triage = real_triage(provider, model, key)

    answers = triage.ask(
        {
            "message": REFUND_MESSAGE,
            "customer": {"plan": "business", "open_orders": [1041, 1077]},
        }
    )

    require_complete_answers(answers)
    assert answers["queue"]["choice"] == "billing"


def test_a_conversation_is_answered(provider, model, key):
    triage = real_triage(provider, model, key)

    answers = triage.ask(
        [
            {"role": "user", "content": "Hi, I have a question about my bill."},
            {"role": "assistant", "content": "Of course. What would you like to know?"},
            {"role": "user", "content": REFUND_MESSAGE},
        ]
    )

    require_complete_answers(answers)
    assert answers["wants_refund"]["verdict"] == "yes"


def test_a_question_added_at_call_time_is_answered(provider, model, key):
    triage = real_triage(provider, model, key)

    answers = triage.ask(
        REFUND_MESSAGE,
        {
            "questions": {
                "names_an_order": question_definition_from_builder_options(
                    "yes_no", {1: "The message names a specific order number.", "yes_above": 0.5}
                )
            }
        },
    )

    assert answers["names_an_order"]["verdict"] == "yes"
    assert triage.facts_about_the_last_call["question_count"] == 4


@pytest.mark.asyncio
async def test_a_procedure_gets_the_same_fields_from_this_provider(
    provider, model, key, tmp_path: Path
):
    if not os.environ.get(key):
        pytest.skip(f"{key} is not set")
    procedure_source = TRIAGE_PROCEDURE.replace(
        'provider = "typesafe"', f'provider = "{provider}"'
    ).replace('model = "jev-latest"', f'model = "{model}"')
    runtime = TactusRuntime(
        procedure_id=f"real_decision_{provider}",
        storage_backend=FileStorage(storage_dir=str(tmp_path / "tactus-storage")),
        source_file_path=str((tmp_path / "inline.tac").resolve()),
    )

    result = await runtime.execute(
        procedure_source, context={"message": REFUND_MESSAGE}, format="lua"
    )

    assert result.get("success") is True, result
    assert result["result"]["queue"] == "billing"
    assert result["result"]["refund"] == "yes"
    assert result["result"]["level"] in ("medium", "high")
    assert result["result"]["input_tokens"] > 0
