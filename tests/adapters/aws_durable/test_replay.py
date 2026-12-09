import json
from pathlib import Path

import pytest

pytest.importorskip("aws_durable_execution_sdk_python")
pytest.importorskip("aws_durable_execution_sdk_python_testing")

from aws_durable_execution_sdk_python.lambda_service import OperationStatus

from tactus.dspy.agent import DSPyAgentHandle
from tactus.primitives.procedure import ProcedurePrimitive

from tests.adapters.aws_durable.support import (
    InvocationRecorder,
    build_handler,
    mock_agent_turns,
    registry_with_waiting_approval,
    registry_with_waiting_approval_and_inline_scheduled_continuation,
    run_to_completion,
    step_names,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
EXAMPLE_85 = REPOSITORY_ROOT / "examples" / "85-durable-long-running.tac"

TWO_AGENT_TURNS_AND_CHECKPOINT = """
researcher = Agent { provider = "openai", model = "gpt-6-luna", system_prompt = "Research." }
writer = Agent { provider = "openai", model = "gpt-6-luna", system_prompt = "Write." }

Procedure {
    input = { topic = field.string{required = true} },
    output = { summary = field.string{required = true}, stamp = field.number{required = true} },
    function(input)
        local notes = researcher({message = "Research " .. input.topic})
        local stamp = Step.checkpoint(function() return 41 + 1 end)
        local approved = Human.approve({message = "Continue?", default = false})
        local summary = writer({message = "Write about " .. tostring(notes.output)})
        return { summary = tostring(summary.output) .. " / " .. tostring(notes.output), stamp = stamp }
    end
}
"""

PARENT_WITH_SUB_PROCEDURE_BEFORE_PAUSE = """
Procedure {
    input = { helper_path = field.string{required = true} },
    output = { total = field.number{required = true}, approved = field.boolean{required = true} },
    function(input)
        local helper_result = Procedure.run(input.helper_path, { values = {1, 2, 3} })
        local approved = Human.approve({message = "Continue?", default = false})
        return { total = helper_result.total, approved = approved }
    end
}
"""

SUB_PROCEDURE_WITH_TWO_STEPS = """
Procedure {
    input = { values = field.array{required = true} },
    output = { total = field.number{required = true} },
    function(input)
        local first = Step.checkpoint(function()
            local sum = 0
            for _, value in ipairs(input.values) do sum = sum + value end
            return sum
        end)
        local second = Step.checkpoint(function() return first * 10 end)
        return { total = second }
    end
}
"""


@pytest.fixture
def agent_turn_executions(monkeypatch):
    executions = []
    original = DSPyAgentHandle._execute_turn

    def counting_execute_turn(self, opts):
        executions.append(self.name)
        return original(self, opts)

    monkeypatch.setattr(DSPyAgentHandle, "_execute_turn", counting_execute_turn)
    return executions


def test_multi_step_procedure_runs_each_step_once_across_a_pause_and_replay(agent_turn_executions):
    recorder = InvocationRecorder()
    handler = build_handler(
        TWO_AGENT_TURNS_AND_CHECKPOINT,
        operation_registry=registry_with_waiting_approval(),
        runtime_configurator=mock_agent_turns(
            {"researcher": ["notes on tea"], "writer": ["a summary of tea"]}, recorder
        ),
    )

    result = run_to_completion(handler, {"topic": "tea"})

    assert result.status.value == "SUCCEEDED", result.error
    assert json.loads(result.result) == {"summary": "a summary of tea / notes on tea", "stamp": 42}
    assert recorder.runtime_configurations >= 2
    assert agent_turn_executions == ["researcher", "writer"]
    assert step_names(result) == [
        "00000_agent_researcher_turn",
        "00001_explicit_checkpoint",
        "00002_hitl_approval",
        "00003_agent_writer_turn",
    ]
    assert all(operation.status is OperationStatus.SUCCEEDED for operation in result.operations)


def test_sub_procedure_runs_in_a_child_context_and_is_not_rerun_on_replay(tmp_path, monkeypatch):
    helper_path = tmp_path / "helper.tac"
    helper_path.write_text(SUB_PROCEDURE_WITH_TWO_STEPS)
    sub_procedure_loads = []
    original_loader = ProcedurePrimitive._load_procedure_source

    def counting_loader(self, name):
        sub_procedure_loads.append(name)
        return original_loader(self, name)

    monkeypatch.setattr(ProcedurePrimitive, "_load_procedure_source", counting_loader)
    recorder = InvocationRecorder()
    handler = build_handler(
        PARENT_WITH_SUB_PROCEDURE_BEFORE_PAUSE,
        source_file_path=str(tmp_path / "parent.tac"),
        operation_registry=registry_with_waiting_approval(),
        runtime_configurator=mock_agent_turns({}, recorder),
    )

    result = run_to_completion(handler, {"helper_path": str(helper_path)})

    assert result.status.value == "SUCCEEDED", result.error
    assert json.loads(result.result) == {"total": 60, "approved": True}
    assert recorder.runtime_configurations >= 2
    assert len(sub_procedure_loads) == 1
    assert step_names(result) == ["00000_procedure_call", "00001_hitl_approval"]
    child_context_operation = result.operations[0]
    assert child_context_operation.operation_type.value == "CONTEXT"
    assert [child.name for child in child_context_operation.child_operations] == [
        "00000_explicit_checkpoint",
        "00001_explicit_checkpoint",
    ]


def test_example_85_runs_to_completion_with_test_only_mappings_for_the_waits(agent_turn_executions):
    recorder = InvocationRecorder()
    handler = build_handler(
        EXAMPLE_85,
        operation_registry=registry_with_waiting_approval_and_inline_scheduled_continuation(),
        runtime_configurator=mock_agent_turns(
            {"drafter": ["Version 2.0 is out. It is faster."]}, recorder
        ),
    )

    result = run_to_completion(
        handler, {"topic": "the 2.0 release", "cooling_off_until": "2000-01-01T00:00:00Z"}
    )

    assert result.status.value == "SUCCEEDED", result.error
    assert json.loads(result.result) == {
        "approved": True,
        "announcement": "Version 2.0 is out. It is faster.",
    }
    assert recorder.runtime_configurations >= 2
    assert agent_turn_executions == ["drafter"]
    assert step_names(result) == [
        "00000_agent_drafter_turn",
        "00001_hitl_approval",
        "00002_scheduled_continuation",
    ]


def test_example_85_executes_the_agent_turn_once_then_stops_at_the_unmapped_approval(
    agent_turn_executions,
):
    handler = build_handler(
        EXAMPLE_85,
        runtime_configurator=mock_agent_turns({"drafter": ["Version 2.0 is out. It is faster."]}),
    )

    result = run_to_completion(handler, {"topic": "the 2.0 release"})

    assert result.status.value == "FAILED"
    assert "00001_hitl_approval" in result.error.message
    assert "no durable operation registered" in result.error.message
    assert agent_turn_executions == ["drafter"]
    assert step_names(result) == ["00000_agent_drafter_turn"]
    assert result.operations[0].status is OperationStatus.SUCCEEDED
