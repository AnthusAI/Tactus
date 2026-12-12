import logging

import pytest

from tactus.adapters.memory import MemoryStorage
from tactus.core.mocking import MockManager, set_current_mock_manager
from tactus.core.runtime import TactusRuntime
from tactus.policy.command_permit_decision_point import CommandPermitDecisionPoint
from tactus.policy.decision_point import PolicyEvent
from tactus.policy.vocabulary import COMMAND_ACTION_GROUP, TOOL_ACTION_GROUP
from tactus.testing.mock_hitl import MockHITLHandler

PROCEDURE_WITHOUT_ANY_POLICY = """
say = Tool { use = "cli.echo", description = "Echo text" }

Procedure {
    output = { outcome = field.string{required = true} },
    function(input)
        local succeeded, outcome = pcall(function() return say({text = "hi"}) end)
        return { outcome = tostring(outcome) }
    end
}
"""


@pytest.fixture(autouse=True)
def isolated_operator_configuration(monkeypatch, tmp_path):
    monkeypatch.setenv("TACTUS_MOCK_MODE", "1")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("TACTUS_REQUIRE_COMMAND_PERMIT", raising=False)


async def run_without_policy(tmp_path, **runtime_options):
    procedure_file = tmp_path / "procedure.tac"
    procedure_file.write_text(PROCEDURE_WITHOUT_ANY_POLICY)
    runtime = TactusRuntime(
        procedure_id="command_permit_without_policy",
        storage_backend=MemoryStorage(),
        hitl_handler=MockHITLHandler(),
        source_file_path=str(procedure_file),
        **runtime_options,
    )
    runtime.mock_manager = MockManager()
    set_current_mock_manager(runtime.mock_manager)
    runtime.mock_all_agents = True
    execution_result = await runtime.execute(PROCEDURE_WITHOUT_ANY_POLICY, format="lua")
    return runtime, execution_result


@pytest.mark.asyncio
async def test_a_program_tool_without_any_policy_runs_and_warns_once(tmp_path, caplog):
    with caplog.at_level(logging.WARNING):
        runtime, execution_result = await run_without_policy(tmp_path)
    assert execution_result["success"] is True, execution_result
    assert "Denied by policy" not in execution_result["result"]["outcome"]
    warnings = [
        record.getMessage()
        for record in caplog.records
        if "allowed without an operator permit" in record.getMessage()
    ]
    assert len(warnings) == 1
    assert "say" in warnings[0] and "--require-command-permit" in warnings[0]
    assert [decision.verdict for decision in runtime.policy_decision_point.decision_history] == [
        "allow"
    ]


@pytest.mark.asyncio
async def test_a_program_tool_without_any_policy_is_denied_when_strict(tmp_path, caplog):
    with caplog.at_level(logging.WARNING):
        runtime, execution_result = await run_without_policy(tmp_path, require_command_permit=True)
    assert execution_result["success"] is True, execution_result
    assert (
        'no operator policy permits Tactus::Action::"say", which runs a program'
        in execution_result["result"]["outcome"]
    )
    assert not [r for r in caplog.records if "allowed without an operator permit" in r.getMessage()]


@pytest.mark.asyncio
async def test_strict_mode_can_come_from_user_configuration(tmp_path, monkeypatch):
    configuration_directory = tmp_path / "home" / ".tactus"
    configuration_directory.mkdir(parents=True)
    (configuration_directory / "config.yml").write_text(
        "procedure_access:\n  require_command_permit: true\n"
    )
    _, execution_result = await run_without_policy(tmp_path)
    assert "no operator policy permits" in execution_result["result"]["outcome"]


@pytest.mark.asyncio
async def test_strict_mode_can_come_from_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("TACTUS_REQUIRE_COMMAND_PERMIT", "1")
    _, execution_result = await run_without_policy(tmp_path)
    assert "no operator policy permits" in execution_result["result"]["outcome"]


def test_the_decision_point_governs_only_command_and_python_function_tools():
    decision_point = CommandPermitDecisionPoint(
        {"say": (COMMAND_ACTION_GROUP,), "other": ("Tool",)}, require_command_permit=False
    )
    assert decision_point.governs_action(TOOL_ACTION_GROUP, "say")
    assert not decision_point.governs_action(TOOL_ACTION_GROUP, "other")
    assert decision_point.request(
        PolicyEvent(kind="request", action_name="say", agent_name="a")
    ).allowed
