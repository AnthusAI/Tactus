import json
from datetime import datetime, timezone

from tactus.adapters.agentcore.child_waits import (
    AgentCoreRuntimeChildStarter,
    ParentNotifier,
    child_session_id,
)
from tactus.adapters.agentcore.resume_scheduler import EventBridgeResumeScheduler


class RecordingClient:
    def __init__(self):
        self.calls = []

    def create_schedule(self, **request):
        self.calls.append(("create_schedule", request))

    def invoke_agent_runtime(self, **request):
        self.calls.append(("invoke_agent_runtime", request))


def test_scheduler_creates_a_one_time_schedule_with_a_raw_json_payload():
    client = RecordingClient()
    scheduler = EventBridgeResumeScheduler("arn:runtime", "arn:role", client=client)
    scheduler.schedule_resume(
        "session-" + "a" * 30, datetime(2026, 12, 10, 8, 30, 5, tzinfo=timezone.utc)
    )
    _, request = client.calls[0]
    assert request["ScheduleExpression"] == "at(2026-12-10T08:30:05)"
    assert request["ActionAfterCompletion"] == "DELETE"
    assert request["Target"]["Arn"].endswith("aws-sdk:bedrockagentcore:invokeAgentRuntime")
    target_input = json.loads(request["Target"]["Input"])
    assert target_input["AgentRuntimeArn"] == "arn:runtime"
    assert json.loads(target_input["Payload"]) == {"resume": []}
    assert len(request["Name"]) <= 64


def test_child_session_ids_are_long_enough_and_stable():
    first = child_session_id("parent-session", "alpha")
    assert len(first) >= 33
    assert first == child_session_id("parent-session", "alpha")
    assert first != child_session_id("parent-session", "beta")


def test_child_starter_sends_the_parent_link_to_the_child_runtime():
    client = RecordingClient()
    AgentCoreRuntimeChildStarter("arn:parent", client=client).start(
        "procedure", "parent-session", {"id": "alpha", "payload": {"count": 3}}, 2
    )
    _, request = client.calls[0]
    assert request["agentRuntimeArn"] == "arn:parent"
    assert request["runtimeSessionId"] == child_session_id("parent-session", "alpha")
    body = json.loads(request["payload"])
    assert body["input"] == {"count": 3}
    assert body["parent"] == {
        "runtime_arn": "arn:parent",
        "session_id": "parent-session",
        "child_id": "alpha",
        "depth": 2,
    }


def test_parent_notifier_resumes_the_parent_session_with_the_child_result():
    client = RecordingClient()
    link = {"runtime_arn": "arn:parent", "session_id": "parent-session", "child_id": "alpha"}
    ParentNotifier(client=client).notify_parent(link, {"status": "COMPLETED", "result": {"n": 1}})
    _, request = client.calls[0]
    assert request["runtimeSessionId"] == "parent-session"
    assert json.loads(request["payload"]) == {
        "resume": [
            {"kind": "child_result", "id": "alpha", "status": "succeeded", "result": {"n": 1}}
        ]
    }
