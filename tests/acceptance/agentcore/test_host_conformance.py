import time
from datetime import datetime, timedelta, timezone

import pytest

from tactus.adapters.agentcore.memory_storage import AgentCoreMemoryStorage
from tests.acceptance.agentcore.conftest import new_session_id

pytestmark = pytest.mark.real_aws

SETTLE_TIMEOUT_SECONDS = 240
POLL_SECONDS = 5


def stored_status(deployed, procedure_name, session_id):
    storage = AgentCoreMemoryStorage(deployed.memory_id)
    return storage.load_procedure_metadata(f"{procedure_name}-{session_id}").status


def wait_until_stored_status(deployed, procedure_name, session_id, expected):
    deadline = time.time() + SETTLE_TIMEOUT_SECONDS
    status = None
    while time.time() < deadline:
        status = stored_status(deployed, procedure_name, session_id)
        if status == expected:
            return
        time.sleep(POLL_SECONDS)
    raise AssertionError(f"status stayed {status!r}, expected {expected!r}")


def test_a_procedure_completes_and_a_session_replays(conformance_runtime):
    session_id = new_session_id("sum")
    first = conformance_runtime.invoke(session_id, {"input": {"count": 10}})
    second = conformance_runtime.invoke(session_id, {"input": {"count": 4}})
    other = conformance_runtime.invoke(new_session_id("sum"), {"input": {"count": 3}})
    assert first == {"status": "COMPLETED", "result": {"total": 55}}
    assert second["result"] == {"total": 10}
    assert other["result"] == {"total": 6}


def test_a_person_can_answer_a_waiting_request(conformance_runtime):
    session_id = new_session_id("approval")
    waiting = conformance_runtime.invoke(session_id, {"input": {"scenario": "approval"}})
    assert waiting["status"] == "WAITING_FOR_HUMAN"
    request_id = waiting["request"]["request_id"]
    resumed = conformance_runtime.invoke(
        session_id,
        {"resume": [{"kind": "human_response", "request_id": request_id, "value": True}]},
    )
    assert resumed == {"status": "COMPLETED", "result": {"approved": True}}


def test_an_unanswered_request_times_out_by_itself(conformance_runtime):
    session_id = new_session_id("timeout")
    waiting = conformance_runtime.invoke(
        session_id, {"input": {"scenario": "approval", "approval_timeout_seconds": 70}}
    )
    assert waiting["status"] == "WAITING_FOR_HUMAN"
    wait_until_stored_status(conformance_runtime, "conformance", session_id, "COMPLETED")
    finished = conformance_runtime.invoke(session_id, {"resume": []})
    assert finished == {"status": "COMPLETED", "result": {"approved": False}}


def test_a_deferred_run_resumes_when_it_is_due(conformance_runtime):
    session_id = new_session_id("defer")
    resume_at = (datetime.now(timezone.utc) + timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    waiting = conformance_runtime.invoke(
        session_id, {"input": {"scenario": "defer", "resume_at": resume_at}}
    )
    assert waiting["status"] == "WAITING_FOR_TIME"
    wait_until_stored_status(conformance_runtime, "conformance", session_id, "COMPLETED")
    assert conformance_runtime.invoke(session_id, {"resume": []})["result"] == {"done": True}


def test_children_report_back_to_their_parent(conformance_runtime):
    session_id = new_session_id("children")
    waiting = conformance_runtime.invoke(session_id, {"input": {"scenario": "children"}})
    assert waiting["status"] == "WAITING_FOR_CHILDREN"
    wait_until_stored_status(conformance_runtime, "conformance", session_id, "COMPLETED")
    finished = conformance_runtime.invoke(session_id, {"resume": []})
    assert finished["result"] == {"statuses": ["succeeded", "succeeded"]}


def test_policy_denies_a_file_write_inside_the_runtime(policy_runtime):
    outcome = policy_runtime.invoke(new_session_id("policy"), {"input": {}})
    assert outcome["status"] == "COMPLETED"
    assert outcome["result"]["file_write_allowed"] is False
    assert "Denied by policy" in outcome["result"]["failure"]
