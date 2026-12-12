from pathlib import Path

import pytest

from tactus.adapters.file_storage import FileStorage
from tactus.core import TactusRuntime
from tactus.decisions import decision_primitive
from tactus.validation.validator import TactusValidator
from tests.decisions.recorded_provider_responses import JEV_RESPONSE

TRIAGE_PROCEDURE = """
triage = Decision {
    provider = "typesafe",
    model = "jev-latest",
    questions = {
        wants_refund = question.yes_no {
            "The customer is asking for a refund.",
            yes_above = 0.7,
            no_below = 0.3,
        },
        queue = question.choice {
            "Which queue should handle this message?",
            options = { billing = "Charges and refunds", technical = true, sales = true },
        },
        urgency = question.score {
            "How urgent is this message?",
            levels = { "low", "medium", "high" },
        },
    }
}

Procedure {
    input = { message = field.string{required = true} },
    output = {
        queue = field.string{required = true},
        refund = field.string{required = true},
        level = field.string{required = true},
        model = field.string{required = true},
        input_tokens = field.number{required = true},
    },
    function(input)
        local answers = triage(input.message)
        local last_call = triage.last_call()
        return {
            queue = answers.queue.choice,
            refund = answers.wants_refund.verdict,
            level = answers.urgency.level,
            model = last_call.model,
            input_tokens = last_call.usage.input_tokens,
        }
    end
}
""".strip()


@pytest.mark.asyncio
async def test_a_procedure_asks_the_provider_once_and_reads_answers_and_call_facts(
    tmp_path: Path, monkeypatch
) -> None:
    requests_sent = []

    def record_instead_of_sending(provider_adapter, http_request, timeout_seconds, **details):
        requests_sent.append(http_request)
        return JEV_RESPONSE

    monkeypatch.setenv("TYPESAFE_API_KEY", "key-for-this-test")
    monkeypatch.delenv("TACTUS_MOCK_MODE", raising=False)
    monkeypatch.setattr(
        decision_primitive, "send_provider_request_over_https", record_instead_of_sending
    )
    runtime = TactusRuntime(
        procedure_id="decision_triage_test",
        storage_backend=FileStorage(storage_dir=str(tmp_path / "tactus-storage")),
        source_file_path=str((tmp_path / "inline.tac").resolve()),
    )

    result = await runtime.execute(
        TRIAGE_PROCEDURE, context={"message": "I was charged twice."}, format="lua"
    )

    assert result.get("success") is True, result
    assert result["result"] == {
        "queue": "billing",
        "refund": "yes",
        "level": "high",
        "model": "jev-1.14.0",
        "input_tokens": 405,
    }
    assert len(requests_sent) == 1
    assert requests_sent[0].json_body["state"] == "I was charged twice."
    assert sorted(requests_sent[0].json_body["questions"]) == [
        "queue",
        "urgency",
        "wants_refund",
    ]


def validation_errors_for(source: str, tmp_path: Path) -> list[str]:
    procedure_file = tmp_path / "procedure.tac"
    procedure_file.write_text(source)
    validation_result = TactusValidator().validate_file(str(procedure_file))
    return [str(error.message) for error in validation_result.errors]


def test_validation_accepts_a_well_formed_decision(tmp_path: Path) -> None:
    assert validation_errors_for(TRIAGE_PROCEDURE, tmp_path) == []


@pytest.mark.parametrize(
    "well_formed_text, malformed_text, expected_error",
    [
        ("yes_above = 0.7", "yes_above = 1.7", "yes_above"),
        ('provider = "typesafe"', 'provider = "somewhere"', "somewhere"),
        ("question.yes_no {", "question.box {", "box"),
        ('levels = { "low", "medium", "high" }', 'levels = { "low" }', "levels"),
    ],
)
def test_validation_reports_a_malformed_decision_before_anything_runs(
    tmp_path: Path, well_formed_text: str, malformed_text: str, expected_error: str
) -> None:
    assert well_formed_text in TRIAGE_PROCEDURE
    malformed_procedure = TRIAGE_PROCEDURE.replace(well_formed_text, malformed_text, 1)

    errors = validation_errors_for(malformed_procedure, tmp_path)

    assert errors, "expected validation to fail"
    assert any(expected_error in error for error in errors), errors


def test_a_name_kept_real_ignores_a_mock_registered_afterwards() -> None:
    from tactus.core.mocking import MockManager

    mock_manager = MockManager()
    mock_manager.keep_real("triage")
    mock_manager.register_mock("triage", {"output": {"wants_refund": 0.9}})
    mock_manager.enable_mock("triage")

    assert mock_manager.get_mock_response("triage", {"evidence": "anything"}) is None
    mock_manager.register_mock("other", {"output": {"wants_refund": 0.9}})
    assert mock_manager.get_mock_response("other", {}) == {"wants_refund": 0.9}
