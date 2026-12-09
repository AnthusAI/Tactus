import json

import pytest

pytest.importorskip("aws_durable_execution_sdk_python")
pytest.importorskip("aws_durable_execution_sdk_python_testing")

from aws_durable_execution_sdk_python.exceptions import SuspendExecution

from tactus.adapters.aws_durable import execution_context as execution_context_module
from tactus.adapters.aws_durable.bridge import run_coroutine_to_completion

from tests.adapters.aws_durable.support import (
    InvocationRecorder,
    build_handler,
    mock_agent_turns,
    ApprovalAnswerer,
    run_answering_approvals,
    step_names,
)

PROCEDURE_THAT_CATCHES_THE_PAUSE_WITH_PCALL = """
local probe = require("probe")

Procedure {
    output = { reached_after_pcall = field.boolean{required = true} },
    function(input)
        local ok, error_value = pcall(function()
            return Human.approve({message = "Continue?", default = false})
        end)
        probe.record("after pcall, ok=" .. tostring(ok))
        local later = Step.checkpoint(function() return "later" end)
        probe.record("after step")
        return { reached_after_pcall = true }
    end
}
"""

PROCEDURE_THAT_CATCHES_THE_PAUSE_WITH_NESTED_XPCALL = """
local probe = require("probe")

Procedure {
    output = { finished = field.boolean{required = true} },
    function(input)
        local ok = xpcall(function()
            pcall(function() Human.approve({message = "Continue?", default = false}) end)
            probe.record("inside xpcall after inner pcall")
        end, function(message) return message end)
        probe.record("after xpcall")
        return { finished = true }
    end
}
"""


def run_pcall_procedure(source, monkeypatch=None, disable_lua_guard=False):
    recorder = InvocationRecorder()
    answerer = ApprovalAnswerer(lambda notice: True)
    if disable_lua_guard:
        monkeypatch.setattr(execution_context_module, "install_suspension_guard", lambda *_: None)
    handler = build_handler(
        source,
        operation_registry=answerer.registry(),
        runtime_configurator=mock_agent_turns({}, recorder),
    )
    return run_answering_approvals(handler, answerer), recorder


def test_lua_pcall_cannot_swallow_a_durable_suspension():
    result, recorder = run_pcall_procedure(PROCEDURE_THAT_CATCHES_THE_PAUSE_WITH_PCALL)

    assert result.status.value == "SUCCEEDED", result.error
    assert json.loads(result.result) == {"reached_after_pcall": True}
    assert recorder.probe_events == ["after pcall, ok=true", "after step"]
    assert step_names(result) == ["00000_hitl_approval", "00001_explicit_checkpoint"]


def test_lua_code_after_a_pcall_around_a_pause_runs_only_after_the_resume():
    _, recorder = run_pcall_procedure(PROCEDURE_THAT_CATCHES_THE_PAUSE_WITH_PCALL)

    assert recorder.probe_events.count("after pcall, ok=true") == 1


def test_nested_pcall_and_xpcall_do_not_let_procedure_code_continue_after_a_pause():
    result, recorder = run_pcall_procedure(PROCEDURE_THAT_CATCHES_THE_PAUSE_WITH_NESTED_XPCALL)

    assert result.status.value == "SUCCEEDED", result.error
    assert recorder.probe_events == ["inside xpcall after inner pcall", "after xpcall"]


def test_suspension_still_wins_even_if_the_lua_guard_is_absent(monkeypatch):
    result, recorder = run_pcall_procedure(
        PROCEDURE_THAT_CATCHES_THE_PAUSE_WITH_PCALL, monkeypatch, disable_lua_guard=True
    )

    assert result.status.value == "SUCCEEDED", result.error
    assert step_names(result) == ["00000_hitl_approval", "00001_explicit_checkpoint"]


def test_a_caught_suspension_is_reraised_after_the_runtime_returns(monkeypatch):
    procedure_without_durable_calls_after_pcall = """
    Procedure {
        output = { done = field.boolean{required = true} },
        function(input)
            pcall(function() Human.approve({message = "Continue?", default = false}) end)
            return { done = true }
        end
    }
    """
    monkeypatch.setattr(execution_context_module, "install_suspension_guard", lambda *_: None)
    answerer = ApprovalAnswerer(lambda notice: True)
    handler = build_handler(
        procedure_without_durable_calls_after_pcall,
        operation_registry=answerer.registry(),
        runtime_configurator=mock_agent_turns({}),
    )

    result = run_answering_approvals(handler, answerer)

    assert result.status.value == "SUCCEEDED", result.error
    assert step_names(result) == ["00000_hitl_approval"]


def test_bridge_returns_the_coroutine_value():
    async def produce():
        return {"value": 3}

    assert run_coroutine_to_completion(produce) == {"value": 3}


def test_bridge_reraises_sdk_suspension_unchanged_and_not_as_an_exception_subclass():
    suspension = SuspendExecution("pause")

    async def pause():
        raise suspension

    with pytest.raises(SuspendExecution) as raised:
        run_coroutine_to_completion(pause)

    assert raised.value is suspension
    assert not isinstance(raised.value, Exception)


@pytest.mark.asyncio
async def test_bridge_works_when_called_from_a_thread_with_a_running_event_loop():
    suspension = SuspendExecution("pause")

    async def pause():
        raise suspension

    async def produce():
        return "done"

    assert run_coroutine_to_completion(produce) == "done"
    with pytest.raises(SuspendExecution) as raised:
        run_coroutine_to_completion(pause)
    assert raised.value is suspension
