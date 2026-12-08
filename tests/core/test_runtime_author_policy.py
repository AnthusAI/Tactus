import subprocess
import sys
import textwrap

import pytest

from tactus.adapters.memory import MemoryStorage
from tactus.core.mocking import MockManager, set_current_mock_manager
from tactus.core.runtime import TactusRuntime
from tactus.protocols.models import PolicyDecisionEvent
from tactus.testing.mock_hitl import MockHITLHandler

GREETER_PROCEDURE_WITHOUT_POLICY = textwrap.dedent("""
    local done = require("tactus.tools.done")

    greeter = Agent {
        provider = "openai",
        model = "gpt-4o-mini",
        system_prompt = "Greet the person by name using say_hello, then call done.",
        tools = { done },
        inline_tools = {
            {
                name = "say_hello",
                description = "Greet someone by name",
                input = { name = field.string{required = true} },
                handler = function(arguments)
                    return "Hello, " .. arguments.name .. "!"
                end
            },
            {
                name = "send_email",
                description = "Send an email",
                input = {
                    to = field.string{required = true},
                    body = field.string{required = true}
                },
                handler = function(arguments)
                    return "sent"
                end
            },
        }
    }

    POLICY_PLACEHOLDER

    Procedure {
        output = { greeting = field.string{required = true} },
        function(input)
            local result = greeter()
            return { greeting = tostring(result.output) }
        end
    }
    """)

HELLO_WORLD_POLICY_BLOCK = """
Policy([[
@id("baseline")
permit (principal, action, resource);

@id("no_email")
forbid (principal, action == Tactus::Action::"send_email", resource);
]])
"""


class RecordingLogHandler:
    def __init__(self):
        self.recorded_events = []

    def log(self, event):
        self.recorded_events.append(event)


def procedure_source_with(policy_block):
    return GREETER_PROCEDURE_WITHOUT_POLICY.replace("POLICY_PLACEHOLDER", policy_block)


async def run_greeter(tmp_path, policy_block, mocked_tool_calls, extra_files=None):
    procedure_file = tmp_path / "greeter.tac"
    procedure_source = procedure_source_with(policy_block)
    procedure_file.write_text(procedure_source)
    for extra_file_name, extra_file_text in (extra_files or {}).items():
        (tmp_path / extra_file_name).write_text(extra_file_text)
    recording_log_handler = RecordingLogHandler()
    runtime = TactusRuntime(
        procedure_id="test_greeter",
        storage_backend=MemoryStorage(),
        hitl_handler=MockHITLHandler(),
        log_handler=recording_log_handler,
        source_file_path=str(procedure_file),
    )
    runtime.mock_manager = MockManager()
    set_current_mock_manager(runtime.mock_manager)
    runtime.mock_all_agents = True
    runtime.external_agent_mocks = {
        "greeter": [{"message": "Hello, Ryan!", "tool_calls": mocked_tool_calls}]
    }
    execution_result = await runtime.execute(procedure_source, format="lua")
    return runtime, execution_result, recording_log_handler.recorded_events


@pytest.mark.asyncio
async def test_inline_policy_is_enforced_and_decisions_are_logged(tmp_path, monkeypatch):
    monkeypatch.setenv("TACTUS_MOCK_MODE", "1")
    runtime, execution_result, recorded_events = await run_greeter(
        tmp_path,
        HELLO_WORLD_POLICY_BLOCK,
        [
            {"tool": "say_hello", "args": {"name": "Ryan"}},
            {"tool": "send_email", "args": {"to": "a@example.com", "body": "hi"}},
            {"tool": "done", "args": {"reason": "Greeted"}},
        ],
    )

    assert execution_result["success"], execution_result.get("error")
    assert runtime.tool_primitive.called("say_hello")
    assert not runtime.tool_primitive.called("send_email")
    policy_decisions = [
        (event.action_name, event.verdict, event.deciding_rules)
        for event in recorded_events
        if isinstance(event, PolicyDecisionEvent)
    ]
    assert policy_decisions == [
        ("model.call", "allow", ["baseline"]),
        ("say_hello", "allow", ["baseline"]),
        ("send_email", "deny", ["no_email"]),
        ("done", "allow", ["baseline"]),
    ]


@pytest.mark.asyncio
async def test_policy_can_come_from_a_file_beside_the_procedure(tmp_path, monkeypatch):
    monkeypatch.setenv("TACTUS_MOCK_MODE", "1")
    policy_file_text = HELLO_WORLD_POLICY_BLOCK.split("[[", 1)[1].rsplit("]]", 1)[0]
    runtime, execution_result, _ = await run_greeter(
        tmp_path,
        'Policy { from = "greeter.dw" }',
        [{"tool": "send_email", "args": {"to": "a", "body": "b"}}],
        extra_files={"greeter.dw": policy_file_text},
    )

    assert execution_result["success"], execution_result.get("error")
    assert runtime.tool_primitive.policy_decisions_for("send_email")[0]["deciding_rules"] == [
        "no_email"
    ]


@pytest.mark.asyncio
async def test_missing_policy_file_stops_the_run(tmp_path, monkeypatch):
    monkeypatch.setenv("TACTUS_MOCK_MODE", "1")
    runtime, execution_result, _ = await run_greeter(
        tmp_path,
        'Policy { from = "missing.dw" }',
        [{"tool": "say_hello", "args": {"name": "Ryan"}}],
    )

    assert not execution_result["success"]
    assert "missing.dw could not be read" in execution_result["error"]
    assert not runtime.tool_primitive.called("say_hello")


@pytest.mark.asyncio
async def test_policy_naming_an_unknown_tool_stops_the_run_before_anything_executes(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("TACTUS_MOCK_MODE", "1")
    runtime, execution_result, recorded_events = await run_greeter(
        tmp_path,
        HELLO_WORLD_POLICY_BLOCK.replace('"send_email"', '"send_emial"'),
        [{"tool": "say_hello", "args": {"name": "Ryan"}}],
    )

    assert not execution_result["success"]
    assert 'unrecognized action `Tactus::Action::"send_emial"`' in execution_result["error"]
    assert "greeter.tac" in execution_result["error"]
    assert not runtime.tool_primitive.called("say_hello")
    assert not any(isinstance(event, PolicyDecisionEvent) for event in recorded_events)


@pytest.mark.asyncio
async def test_policy_that_does_not_parse_stops_the_run(tmp_path, monkeypatch):
    monkeypatch.setenv("TACTUS_MOCK_MODE", "1")
    runtime, execution_result, _ = await run_greeter(
        tmp_path,
        "Policy([[ permit (principal, action resource); ]])",
        [{"tool": "say_hello", "args": {"name": "Ryan"}}],
    )

    assert not execution_result["success"]
    assert "Policy error: line 1 of the policy" in execution_result["error"]
    assert runtime.tool_primitive is None


@pytest.mark.asyncio
async def test_procedure_without_policy_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.setenv("TACTUS_MOCK_MODE", "1")
    runtime, execution_result, recorded_events = await run_greeter(
        tmp_path,
        "",
        [{"tool": "send_email", "args": {"to": "a", "body": "b"}}],
    )

    assert execution_result["success"], execution_result.get("error")
    assert runtime.tool_primitive.called("send_email")
    assert runtime.policy_decision_point is None
    assert not any(isinstance(event, PolicyDecisionEvent) for event in recorded_events)


def test_procedure_without_policy_never_imports_dogwood(tmp_path):
    procedure_file = tmp_path / "greeter.tac"
    procedure_file.write_text(procedure_source_with(""))
    import_check_script = textwrap.dedent(f"""
        import asyncio, os, sys
        os.environ["TACTUS_MOCK_MODE"] = "1"
        from tactus.adapters.memory import MemoryStorage
        from tactus.core.mocking import MockManager, set_current_mock_manager
        from tactus.core.runtime import TactusRuntime
        from tactus.testing.mock_hitl import MockHITLHandler
        runtime = TactusRuntime(
            procedure_id="test_greeter",
            storage_backend=MemoryStorage(),
            hitl_handler=MockHITLHandler(),
            source_file_path={str(procedure_file)!r},
        )
        runtime.mock_manager = MockManager()
        set_current_mock_manager(runtime.mock_manager)
        runtime.mock_all_agents = True
        runtime.external_agent_mocks = {{"greeter": [{{"message": "hi", "tool_calls": []}}]}}
        result = asyncio.run(runtime.execute(open({str(procedure_file)!r}).read(), format="lua"))
        assert result["success"], result.get("error")
        print("dogwood imported" if "dogwood" in sys.modules else "dogwood not imported")
        """)

    completed_check = subprocess.run(
        [sys.executable, "-c", import_check_script],
        capture_output=True,
        text=True,
        timeout=300,
    )

    assert completed_check.returncode == 0, completed_check.stderr[-2000:]
    assert completed_check.stdout.strip().splitlines()[-1] == "dogwood not imported"
