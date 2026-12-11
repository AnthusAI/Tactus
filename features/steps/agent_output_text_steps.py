import asyncio
import os
import textwrap

from behave import given, then, when

from tactus.adapters.memory import MemoryStorage
from tactus.core.mocking import MockManager, set_current_mock_manager
from tactus.core.runtime import TactusRuntime
from tactus.testing.mock_hitl import MockHITLHandler

AGENT_OUTPUT_PROCEDURE_TEMPLATE = textwrap.dedent("""
    speaker = Agent {
        provider = "openai",
        model = "gpt-4o-mini",
        system_prompt = "Reply briefly.",
        AGENT_OUTPUT_BLOCK
    }

    Procedure {
        output = { reply = field.string{required = true} },
        function(input)
            local result = speaker()
            local output = result.output
            if type(output) == "table" then
                return { reply = "table:" .. tostring(output.verdict) }
            end
            return { reply = "text:" .. tostring(output) }
        end
    }
    """)


@given('a mocked procedure whose output is "reply" and whose agent declares no output')
def step_procedure_with_agent_without_output(context):
    context.agent_output_block = ""
    context.agent_mock_data = None


@given('a mocked procedure whose output is "reply" and whose agent declares output "verdict"')
def step_procedure_with_agent_with_output(context):
    context.agent_output_block = "output = { verdict = field.string{required = true}, reason = field.string{required = true} },"
    context.agent_mock_data = None


@given("the mocked agent says:")
def step_mocked_agent_says(context):
    context.agent_mock_message = context.text.strip()


@given('the mocked agent returns the data verdict "{verdict}"')
def step_mocked_agent_returns_data(context, verdict):
    context.agent_mock_message = "done"
    context.agent_mock_data = {"verdict": verdict, "reason": "because"}


@when("the agent output procedure runs")
def step_agent_output_procedure_runs(context):
    source = AGENT_OUTPUT_PROCEDURE_TEMPLATE.replace(
        "AGENT_OUTPUT_BLOCK", context.agent_output_block
    )
    mock_turn = {"message": context.agent_mock_message, "tool_calls": []}
    if context.agent_mock_data:
        mock_turn["data"] = context.agent_mock_data
    previous_mock_mode = os.environ.get("TACTUS_MOCK_MODE")
    os.environ["TACTUS_MOCK_MODE"] = "1"
    try:
        runtime = TactusRuntime(
            procedure_id="agent-output-text",
            storage_backend=MemoryStorage(),
            hitl_handler=MockHITLHandler(),
        )
        runtime.mock_manager = MockManager()
        set_current_mock_manager(runtime.mock_manager)
        runtime.mock_all_agents = True
        runtime.external_agent_mocks = {"speaker": [mock_turn]}
        context.agent_output_result = asyncio.run(runtime.execute(source, format="lua"))
    finally:
        if previous_mock_mode is None:
            os.environ.pop("TACTUS_MOCK_MODE", None)
        else:
            os.environ["TACTUS_MOCK_MODE"] = previous_mock_mode


@then("the agent result output is the text:")
def step_agent_result_output_is_text(context):
    expected_text = context.text.strip()
    result = context.agent_output_result
    assert result.get("success"), result
    assert result["result"]["reply"] == f"text:{expected_text}", result


@then('the agent result output is a table with verdict "{verdict}"')
def step_agent_result_output_is_table(context, verdict):
    result = context.agent_output_result
    assert result.get("success"), result
    assert result["result"]["reply"] == f"table:{verdict}", result
