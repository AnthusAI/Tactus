import json
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from tactus.adapters.agentcore.invocation_handler import (
    ProcedureInvocationFailedError,
    create_invocation_handler,
)
from tactus.adapters.agentcore.runtime_app import build_runtime_app

SUMMING_PROCEDURE = """
Procedure {
    input = { count = field.number{required = true} },
    output = { total = field.number{required = true} },
    function(input)
        local running_total = 0
        for number = 1, input.count do
            running_total = running_total + number
        end
        return { total = running_total }
    end
}
"""

FAILING_PROCEDURE = """
Procedure {
    function(input)
        error("deliberate failure")
    end
}
"""


@pytest.fixture
def summing_procedure_path(tmp_path: Path) -> Path:
    procedure_path = tmp_path / "summing.tac"
    procedure_path.write_text(SUMMING_PROCEDURE)
    return procedure_path


def test_invocation_returns_the_procedure_result(summing_procedure_path):
    handler = create_invocation_handler(summing_procedure_path)
    assert handler({"count": 10}, "session-one") == {"total": 55}


def test_failed_procedure_raises(tmp_path):
    failing_path = tmp_path / "failing.tac"
    failing_path.write_text(FAILING_PROCEDURE)
    with pytest.raises(ProcedureInvocationFailedError):
        create_invocation_handler(failing_path)({}, "session-one")


def test_runtime_app_serves_invocations_and_ping(summing_procedure_path):
    client = TestClient(build_runtime_app(summing_procedure_path))
    assert client.get("/ping").json()["status"] in ("Healthy", "HealthyBusy")
    response = client.post(
        "/invocations",
        content=json.dumps({"count": 4}),
        headers={"X-Amzn-Bedrock-AgentCore-Runtime-Session-Id": "session-two"},
    )
    assert response.status_code == 200
    assert response.json() == {"total": 10}


def test_the_session_can_be_invoked_again(summing_procedure_path):
    handler = create_invocation_handler(summing_procedure_path)
    assert handler({"count": 3}, "session-three") == {"total": 6}
    assert handler({"count": 5}, "session-three") == {"total": 15}


def test_status_marks_completed_and_failed(tmp_path, summing_procedure_path, monkeypatch):
    from tactus.adapters.agentcore import invocation_handler
    from tactus.adapters.memory import MemoryStorage

    shared_storage = MemoryStorage()
    monkeypatch.setattr(invocation_handler, "build_storage_backend", lambda *_: shared_storage)
    create_invocation_handler(summing_procedure_path)({"count": 2}, "ok-session")
    assert shared_storage.load_procedure_metadata("summing-ok-session").status == "COMPLETED"

    failing_path = tmp_path / "failing.tac"
    failing_path.write_text(FAILING_PROCEDURE)
    with pytest.raises(ProcedureInvocationFailedError):
        create_invocation_handler(failing_path)({}, "bad-session")
    assert shared_storage.load_procedure_metadata("failing-bad-session").status == "FAILED"


def test_concurrent_invocations_of_one_session_run_one_at_a_time(summing_procedure_path):
    import asyncio

    handler = create_invocation_handler(summing_procedure_path)

    async def invoke_both():
        return await asyncio.gather(
            handler.invoke_async({"count": 3}, "session-four"),
            handler.invoke_async({"count": 4}, "session-four"),
        )

    assert asyncio.run(invoke_both()) == [{"total": 6}, {"total": 10}]
