import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from tactus.adapters.agentcore.invocation_handler import create_invocation_handler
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

APPROVAL_PROCEDURE = """
Procedure {
    function(input)
        local approved = Human.approve({message = "Publish it?", timeout = 3600, default = false})
        return { approved = approved }
    end
}
"""

DEFER_PROCEDURE = """
Procedure {
    input = { resume_at = field.string{required = true} },
    function(input)
        Procedure.defer({key = "cooling-off", resume_at = input.resume_at, reason = "wait"})
        return { done = true }
    end
}
"""

CHILDREN_PROCEDURE = """
Procedure {
    function(input)
        local wait = Procedure.await_children({
            mode = "all",
            children = {
                {id = "alpha", payload = {count = 3}},
                {id = "beta", payload = {count = 4}},
            },
        })
        local results = {}
        for _, child in ipairs(wait.children) do
            results[#results + 1] = child.status
        end
        return { statuses = results }
    end
}
"""


def write_procedure(directory: Path, name: str, source: str) -> Path:
    procedure_path = directory / f"{name}.tac"
    procedure_path.write_text(source)
    return procedure_path


class RecordingScheduler:
    def __init__(self):
        self.scheduled = []

    def schedule_resume(self, runtime_session_id, resume_at):
        self.scheduled.append((runtime_session_id, resume_at))


class RecordingChildStarter:
    def __init__(self):
        self.started = []

    def start(self, parent_procedure_id, parent_session_id, child_reference, child_depth):
        self.started.append((child_reference["id"], child_depth))


class RecordingParentNotifier:
    def __init__(self):
        self.notified = []

    def notify_parent(self, parent_link, outcome):
        self.notified.append((parent_link, outcome))


def test_completed_outcome_carries_the_result(tmp_path):
    handler = create_invocation_handler(write_procedure(tmp_path, "summing", SUMMING_PROCEDURE))
    assert handler({"input": {"count": 10}}, "session-one") == {
        "status": "COMPLETED",
        "result": {"total": 55},
    }


def test_failed_procedure_reports_failed_outcome(tmp_path):
    handler = create_invocation_handler(write_procedure(tmp_path, "failing", FAILING_PROCEDURE))
    outcome = handler({}, "session-one")
    assert outcome["status"] == "FAILED"
    assert "deliberate failure" in outcome["error"]


def test_session_can_be_invoked_again(tmp_path):
    handler = create_invocation_handler(write_procedure(tmp_path, "summing", SUMMING_PROCEDURE))
    assert handler({"input": {"count": 3}}, "session-three")["result"] == {"total": 6}
    assert handler({"input": {"count": 5}}, "session-three")["result"] == {"total": 15}


def test_concurrent_invocations_of_one_session_run_one_at_a_time(tmp_path):
    handler = create_invocation_handler(write_procedure(tmp_path, "summing", SUMMING_PROCEDURE))

    async def invoke_both():
        return await asyncio.gather(
            handler.invoke_async({"input": {"count": 3}}, "session-four"),
            handler.invoke_async({"input": {"count": 4}}, "session-four"),
        )

    results = asyncio.run(invoke_both())
    assert [outcome["result"] for outcome in results] == [{"total": 6}, {"total": 10}]


def test_human_request_suspends_and_a_response_resumes(tmp_path):
    notified = []
    handler = create_invocation_handler(
        write_procedure(tmp_path, "approval", APPROVAL_PROCEDURE),
        human_request_notifiers=[notified.append],
    )
    waiting = handler({}, "session-human")
    assert waiting["status"] == "WAITING_FOR_HUMAN"
    request = waiting["request"]
    assert request["message"] == "Publish it?"
    assert request["expires_at"] is not None
    assert len(notified) == 1

    still_waiting = handler({"resume": []}, "session-human")
    assert still_waiting["status"] == "WAITING_FOR_HUMAN"
    assert len(notified) == 1

    resumed = handler(
        {
            "resume": [
                {"kind": "human_response", "request_id": request["request_id"], "value": True}
            ]
        },
        "session-human",
    )
    assert resumed == {"status": "COMPLETED", "result": {"approved": True}}


def test_human_request_timeout_uses_the_default_value(tmp_path):
    current_time = [datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)]
    scheduler = RecordingScheduler()
    handler = create_invocation_handler(
        write_procedure(tmp_path, "approval", APPROVAL_PROCEDURE),
        resume_scheduler=scheduler,
        clock=lambda: current_time[0],
    )
    waiting = handler({}, "session-timeout")
    assert waiting["status"] == "WAITING_FOR_HUMAN"
    assert scheduler.scheduled[0][1] == current_time[0] + timedelta(hours=1)

    current_time[0] += timedelta(hours=2)
    resumed = handler({"resume": []}, "session-timeout")
    assert resumed == {"status": "COMPLETED", "result": {"approved": False}}


def test_defer_waits_for_time_and_schedules_the_resume(tmp_path):
    scheduler = RecordingScheduler()
    resume_at = datetime.now(timezone.utc) + timedelta(hours=2)
    handler = create_invocation_handler(
        write_procedure(tmp_path, "deferring", DEFER_PROCEDURE), resume_scheduler=scheduler
    )
    waiting = handler(
        {"input": {"resume_at": resume_at.isoformat().replace("+00:00", "Z")}}, "session-time"
    )
    assert waiting["status"] == "WAITING_FOR_TIME"
    assert waiting["continuation_key"] == "cooling-off"
    assert scheduler.scheduled[0][0] == "session-time"
    assert abs((scheduler.scheduled[0][1] - resume_at).total_seconds()) < 1


def test_defer_completes_once_due(tmp_path):
    handler = create_invocation_handler(write_procedure(tmp_path, "deferring", DEFER_PROCEDURE))
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
    assert handler({"input": {"resume_at": past}}, "session-due")["result"] == {"done": True}


def test_children_start_once_and_results_resume_the_parent(tmp_path):
    child_starter = RecordingChildStarter()
    handler = create_invocation_handler(
        write_procedure(tmp_path, "parenting", CHILDREN_PROCEDURE), child_starter=child_starter
    )
    waiting = handler({}, "session-parent")
    assert waiting["status"] == "WAITING_FOR_CHILDREN"
    assert child_starter.started == [("alpha", 1), ("beta", 1)]

    partly = handler(
        {"resume": [{"kind": "child_result", "id": "alpha", "status": "succeeded", "result": 6}]},
        "session-parent",
    )
    assert partly["status"] == "WAITING_FOR_CHILDREN"
    assert child_starter.started == [("alpha", 1), ("beta", 1)]

    finished = handler(
        {"resume": [{"kind": "child_result", "id": "beta", "status": "failed", "error": "boom"}]},
        "session-parent",
    )
    assert finished == {"status": "COMPLETED", "result": {"statuses": ["succeeded", "failed"]}}


def test_child_run_notifies_its_parent_when_it_finishes(tmp_path):
    notifier = RecordingParentNotifier()
    handler = create_invocation_handler(
        write_procedure(tmp_path, "summing", SUMMING_PROCEDURE), parent_notifier=notifier
    )
    parent = {"runtime_arn": "arn:runtime", "session_id": "parent-session", "child_id": "alpha"}
    handler({"input": {"count": 3}, "parent": parent}, "child-session")
    assert notifier.notified[0][0] == parent
    assert notifier.notified[0][1]["result"] == {"total": 6}


def test_unknown_resume_event_is_rejected(tmp_path):
    handler = create_invocation_handler(write_procedure(tmp_path, "summing", SUMMING_PROCEDURE))
    with pytest.raises(ValueError):
        handler({"resume": [{"kind": "nonsense"}]}, "session-bad")


def test_runtime_app_serves_invocations_and_ping(tmp_path):
    client = TestClient(build_runtime_app(write_procedure(tmp_path, "summing", SUMMING_PROCEDURE)))
    assert client.get("/ping").json()["status"] in ("Healthy", "HealthyBusy")
    response = client.post(
        "/invocations",
        content=json.dumps({"input": {"count": 4}}),
        headers={"X-Amzn-Bedrock-AgentCore-Runtime-Session-Id": "session-two"},
    )
    assert response.status_code == 200
    assert response.json() == {"status": "COMPLETED", "result": {"total": 10}}


def test_resume_without_input_reuses_the_input_of_the_first_invocation(tmp_path):
    scheduler = RecordingScheduler()
    resume_at = datetime.now(timezone.utc) + timedelta(seconds=1)
    handler = create_invocation_handler(
        write_procedure(tmp_path, "deferring", DEFER_PROCEDURE), resume_scheduler=scheduler
    )
    waiting = handler(
        {"input": {"resume_at": resume_at.isoformat().replace("+00:00", "Z")}}, "session-reuse"
    )
    assert waiting["status"] == "WAITING_FOR_TIME"
    import time

    time.sleep(1.2)
    assert handler({"resume": []}, "session-reuse") == {
        "status": "COMPLETED",
        "result": {"done": True},
    }


def test_children_nested_too_deep_fail_the_run(tmp_path):
    handler = create_invocation_handler(
        write_procedure(tmp_path, "parenting", CHILDREN_PROCEDURE),
        child_starter=RecordingChildStarter(),
    )
    parent = {"runtime_arn": "arn", "session_id": "grandparent", "child_id": "x", "depth": 3}
    outcome = handler({"parent": parent}, "session-deep")
    assert outcome["status"] == "FAILED"
    assert "nested at most 3 deep" in outcome["error"]


def test_a_wait_for_too_many_children_fails_the_run(tmp_path):
    many_children = "".join(f'{{id = "child{index}"}},' for index in range(21))
    source = f"""
Procedure {{
    function(input)
        Procedure.await_children({{ children = {{ {many_children} }} }})
        return {{}}
    end
}}
"""
    handler = create_invocation_handler(
        write_procedure(tmp_path, "wide", source), child_starter=RecordingChildStarter()
    )
    outcome = handler({}, "session-wide")
    assert outcome["status"] == "FAILED"
    assert "exceeds the limit of 20" in outcome["error"]


REACTIVE_PROCEDURE = """
Procedure { mode = "reactive" }
Inbox { sources = {"orders"} }
On.event "any order" { source = "orders", handle = function(event) end }
"""


def test_a_reactive_procedure_fails_at_once_instead_of_waiting_for_events(tmp_path):
    handler = create_invocation_handler(write_procedure(tmp_path, "desk", REACTIVE_PROCEDURE))
    outcome = handler({"input": {}}, "session-one")
    assert outcome["status"] == "FAILED"
    assert "--short-run-session" in outcome["error"]
    assert "desk.tac" in outcome["error"]


DIRECT_TOOL_PROCEDURE = """
issue_refund = Tool {
    description = "Issue a refund",
    input = { order_id = field.string{required = true} },
    function(args)
        return { refunded = args.order_id }
    end
}

Procedure {
    function(input)
        local first = issue_refund({order_id = "o1"})
        local answer = Human.input({message = "Next order?"})
        local second = issue_refund({order_id = answer})
        return { first = first.refunded, second = second.refunded }
    end
}
"""


def test_direct_tool_calls_are_not_repeated_when_a_waiting_run_resumes(tmp_path, monkeypatch):
    from tactus.primitives.tool_handle import ToolHandle

    performed = []
    original = ToolHandle._call_without_policy

    def counting_call(self, arguments):
        performed.append(dict(arguments))
        return original(self, arguments)

    monkeypatch.setattr(ToolHandle, "_call_without_policy", counting_call)
    handler = create_invocation_handler(write_procedure(tmp_path, "refunds", DIRECT_TOOL_PROCEDURE))
    waiting = handler({"input": {}}, "session-one")
    assert waiting["status"] == "WAITING_FOR_HUMAN"
    finished = handler(
        {
            "resume": [
                {
                    "kind": "human_response",
                    "request_id": waiting["request"]["request_id"],
                    "value": "o2",
                }
            ]
        },
        "session-one",
    )
    assert finished == {"status": "COMPLETED", "result": {"first": "o1", "second": "o2"}}
    assert performed == [{"order_id": "o1"}, {"order_id": "o2"}]


REFUND_PROCEDURE = """
issue_refund = Tool {
    description = "Issue a refund",
    input = { amount = field.number{required = true} },
    function(args)
        return "refunded " .. tostring(args.amount)
    end
}

Procedure {
    input = { amount = field.number{required = true} },
    function(input)
        local ok, result = pcall(function() return issue_refund({amount = input.amount}) end)
        return { ok = ok, result = tostring(result) }
    end
}
"""

OPERATOR_REFUND_CAP = """
@id("baseline")
permit (principal, action, resource);

@id("operator_refund_cap")
forbid (principal, action == Tactus::Action::"issue_refund", resource)
when { context.input.amount.greaterThan(decimal("100.0")) };
"""


def test_the_runtime_app_applies_an_operator_policy_named_in_its_environment(tmp_path):
    procedure_path = write_procedure(tmp_path, "refunds", REFUND_PROCEDURE)
    (tmp_path / "operator.dw").write_text(OPERATOR_REFUND_CAP)
    app = build_runtime_app(
        procedure_path,
        environment={"TACTUS_OPERATOR_POLICY_PATH": str(tmp_path / "operator.dw")},
    )
    client = TestClient(app)
    headers = {"X-Amzn-Bedrock-AgentCore-Runtime-Session-Id": "s" * 33}
    allowed = client.post("/invocations", json={"input": {"amount": 50}}, headers=headers).json()
    headers = {"X-Amzn-Bedrock-AgentCore-Runtime-Session-Id": "t" * 33}
    denied = client.post("/invocations", json={"input": {"amount": 500}}, headers=headers).json()
    assert allowed["result"]["ok"] is True
    assert denied["result"]["ok"] is False
    assert "operator_refund_cap" in denied["result"]["result"]


MOCKED_AGENT_PROCEDURE = """
greeter = Agent {
    model = "openai/gpt-4o-mini",
    system_prompt = "Greet the user."
}

Mocks {
    greeter = { message = "Hello from the mock" }
}

Procedure {
    function(input)
        local reply = greeter()
        return { said = reply.output or reply.message or tostring(reply) }
    end
}
"""


def test_mock_mode_runs_mocked_agents_on_the_host_without_a_model_key(tmp_path, monkeypatch):
    monkeypatch.setenv("TACTUS_MOCK_MODE", "1")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    handler = create_invocation_handler(
        write_procedure(tmp_path, "greeting", MOCKED_AGENT_PROCEDURE)
    )
    outcome = handler({"input": {}}, "session-one")
    assert outcome["status"] == "COMPLETED", outcome
    assert "Hello from the mock" in json.dumps(outcome["result"])


AGENT_THEN_APPROVAL_PROCEDURE = """
local done = require("tactus.tools.done")

clerk = Agent {
    model = "openai/gpt-6-luna",
    system_prompt = "Look up the order, then finish.",
    tools = {done}
}

Mocks {
    clerk = {
        tool_calls = {
            {tool = "done", args = {reason = "order A100 is a blue kettle"}}
        },
        message = "looked it up"
    }
}

Procedure {
    function(input)
        clerk()
        local summary = done.last_call() and done.last_call().args.reason or "(no reply)"
        local approved = Human.approve({message = "Refund? " .. summary})
        return { summary = summary, approved = approved }
    end
}
"""


def test_tool_calls_an_agent_turn_made_are_known_again_after_resume(tmp_path, monkeypatch):
    monkeypatch.setenv("TACTUS_MOCK_MODE", "1")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    handler = create_invocation_handler(
        write_procedure(tmp_path, "clerk", AGENT_THEN_APPROVAL_PROCEDURE)
    )
    waiting = handler({"input": {}}, "session-one")
    assert waiting["status"] == "WAITING_FOR_HUMAN", waiting
    finished = handler(
        {
            "resume": [
                {
                    "kind": "human_response",
                    "request_id": waiting["request"]["request_id"],
                    "value": True,
                }
            ]
        },
        "session-one",
    )
    assert finished["status"] == "COMPLETED", finished
    assert finished["result"]["summary"] == "order A100 is a blue kettle"


TWO_TURNS_AROUND_APPROVAL = """
clerk = Agent {
    model = "openai/gpt-6-luna",
    system_prompt = "Help with refunds."
}

Mocks {
    clerk = { message = "noted" }
}

Procedure {
    function(input)
        clerk({message = "Order A100 arrived broken; propose a refund."})
        local approved = Human.approve({message = "Refund A100?"})
        clerk({message = "Approved. Issue the refund you proposed."})
        return { approved = approved }
    end
}
"""


def test_an_agent_resumed_after_approval_still_has_the_earlier_conversation(tmp_path, monkeypatch):
    from tactus.dspy.agent import DSPyAgentHandle

    history_lengths_seen_by_real_turns = []
    original_execute_turn = DSPyAgentHandle._execute_turn

    def recording_execute_turn(self, opts):
        history_lengths_seen_by_real_turns.append(len(self._history))
        return original_execute_turn(self, opts)

    monkeypatch.setattr(DSPyAgentHandle, "_execute_turn", recording_execute_turn)
    monkeypatch.setenv("TACTUS_MOCK_MODE", "1")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    handler = create_invocation_handler(
        write_procedure(tmp_path, "refunds", TWO_TURNS_AROUND_APPROVAL)
    )
    waiting = handler({"input": {}}, "session-one")
    assert waiting["status"] == "WAITING_FOR_HUMAN", waiting
    history_lengths_seen_by_real_turns.clear()
    finished = handler(
        {
            "resume": [
                {
                    "kind": "human_response",
                    "request_id": waiting["request"]["request_id"],
                    "value": True,
                }
            ]
        },
        "session-one",
    )
    assert finished["status"] == "COMPLETED", finished
    # Only the turn after the approval ran for real, and it saw the first turn's messages.
    assert len(history_lengths_seen_by_real_turns) == 1
    assert history_lengths_seen_by_real_turns[0] >= 2


def handler_keeping_runs_in_fake_memory(tmp_path, monkeypatch, procedure_name, source, **options):
    from tactus.adapters.agentcore import invocation_handler as invocation_handler_module
    from tactus.adapters.agentcore.memory_storage import AgentCoreMemoryStorage
    from tests.adapters.agentcore.fake_memory_client import FakeAgentCoreMemoryClient

    fake_client = FakeAgentCoreMemoryClient()
    monkeypatch.setattr(
        invocation_handler_module,
        "build_storage_backend",
        lambda memory_id, region_name, tenant_scope=None, require_tenant_scope=False: AgentCoreMemoryStorage(
            memory_id, client=fake_client
        ),
    )
    handler = create_invocation_handler(
        write_procedure(tmp_path, procedure_name, source), memory_id="memory-1", **options
    )

    def stored_status(runtime_session_id):
        reader = AgentCoreMemoryStorage("memory-1", client=fake_client)
        return reader.read_procedure_status(f"{procedure_name}-{runtime_session_id}")

    return handler, stored_status


def test_a_completed_run_is_stored_as_completed(tmp_path, monkeypatch):
    handler, stored_status = handler_keeping_runs_in_fake_memory(
        tmp_path, monkeypatch, "summing", SUMMING_PROCEDURE
    )
    assert handler({"input": {"count": 4}}, "session-done")["status"] == "COMPLETED"
    assert stored_status("session-done").status == "COMPLETED"


def test_a_failed_run_is_stored_as_failed(tmp_path, monkeypatch):
    handler, stored_status = handler_keeping_runs_in_fake_memory(
        tmp_path, monkeypatch, "failing", FAILING_PROCEDURE
    )
    assert handler({}, "session-failed")["status"] == "FAILED"
    assert stored_status("session-failed").status == "FAILED"


def test_a_waiting_run_is_stored_as_waiting_and_a_resume_stores_completed(tmp_path, monkeypatch):
    handler, stored_status = handler_keeping_runs_in_fake_memory(
        tmp_path, monkeypatch, "approval", APPROVAL_PROCEDURE
    )
    waiting = handler({}, "session-wait")
    report = stored_status("session-wait")
    assert report.status == "WAITING_FOR_HUMAN"
    assert report.waiting_on_message_id == waiting["request"]["request_id"]
    resumed = handler(
        {
            "resume": [
                {
                    "kind": "human_response",
                    "request_id": waiting["request"]["request_id"],
                    "value": True,
                }
            ]
        },
        "session-wait",
    )
    assert resumed == {"status": "COMPLETED", "result": {"approved": True}}
    report = stored_status("session-wait")
    assert report.status == "COMPLETED"
    assert report.waiting_on_message_id is None


def test_a_time_wait_is_stored_as_waiting_for_time(tmp_path, monkeypatch):
    handler, stored_status = handler_keeping_runs_in_fake_memory(
        tmp_path, monkeypatch, "deferring", DEFER_PROCEDURE
    )
    resume_at = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    handler({"input": {"resume_at": resume_at.replace("+00:00", "Z")}}, "session-time-status")
    assert stored_status("session-time-status").status == "WAITING_FOR_TIME"


def test_a_completed_session_invoked_again_replays_and_stays_completed(tmp_path, monkeypatch):
    handler, stored_status = handler_keeping_runs_in_fake_memory(
        tmp_path, monkeypatch, "summing", SUMMING_PROCEDURE
    )
    assert handler({"input": {"count": 3}}, "session-again")["result"] == {"total": 6}
    assert handler({"input": {"count": 5}}, "session-again")["result"] == {"total": 15}
    assert handler({}, "session-again")["result"] == {"total": 15}
    assert stored_status("session-again").status == "COMPLETED"


def test_a_run_that_raises_is_stored_as_failed(tmp_path, monkeypatch):
    from tactus.core.runtime import TactusRuntime

    async def raising_execute(self, *arguments, **keyword_arguments):
        raise RuntimeError("host crashed")

    monkeypatch.setattr(TactusRuntime, "execute", raising_execute)
    handler, stored_status = handler_keeping_runs_in_fake_memory(
        tmp_path, monkeypatch, "summing", SUMMING_PROCEDURE
    )
    with pytest.raises(RuntimeError):
        handler({"input": {"count": 1}}, "session-raised")
    assert stored_status("session-raised").status == "FAILED"


def test_a_short_run_session_keeps_a_waiting_status_for_the_next_run(tmp_path, monkeypatch):
    handler, stored_status = handler_keeping_runs_in_fake_memory(
        tmp_path,
        monkeypatch,
        "approval",
        APPROVAL_PROCEDURE,
        runtime_options={"short_run_session": True},
    )
    waiting = handler({}, "session-short")
    assert stored_status("session-short").status == "WAITING_FOR_HUMAN"
    resumed = handler(
        {
            "resume": [
                {
                    "kind": "human_response",
                    "request_id": waiting["request"]["request_id"],
                    "value": True,
                }
            ]
        },
        "session-short",
    )
    assert resumed["status"] == "COMPLETED"
    assert stored_status("session-short").status == "COMPLETED"
