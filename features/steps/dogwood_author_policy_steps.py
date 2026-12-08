import asyncio
import json
import os
import tempfile
import textwrap
from pathlib import Path

from behave import given, then, when

from tactus.adapters.memory import MemoryStorage
from tactus.core.mocking import MockManager, set_current_mock_manager
from tactus.core.runtime import TactusRuntime
from tactus.protocols.models import PolicyDecisionEvent
from tactus.testing.mock_hitl import MockHITLHandler

GREETER_PROCEDURE_TEMPLATE = textwrap.dedent("""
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

    POLICY_BLOCK

    Procedure {
        output = { greeting = field.string{required = true} },
        function(input)
            local result = greeter()
            return { greeting = tostring(result.output) }
        end
    }
    """)


class PolicyEventRecordingLogHandler:
    def __init__(self):
        self.recorded_events = []

    def log(self, event):
        self.recorded_events.append(event)


@given("a greeter procedure with the tools say_hello, send_email and done")
def step_greeter_procedure(context):
    context.greeter_directory = Path(tempfile.mkdtemp(prefix="tactus_policy_"))
    context.greeter_policy_block = ""
    context.greeter_mocked_tool_calls = []


@given("the greeter's policy is:")
def step_greeter_inline_policy(context):
    context.greeter_policy_block = "Policy([[\n" + context.text + "\n]])"


@given("the greeter's Policy block is '{policy_block}'")
def step_greeter_policy_block(context, policy_block):
    context.greeter_policy_block = policy_block


@given('a policy file "{policy_file_name}" beside the procedure containing:')
def step_policy_file_beside_procedure(context, policy_file_name):
    (context.greeter_directory / policy_file_name).write_text(context.text)


@given("the greeter agent will call {tool_name} with {tool_arguments_json}")
def step_greeter_will_call(context, tool_name, tool_arguments_json):
    context.greeter_mocked_tool_calls.append(
        {"tool": tool_name, "args": json.loads(tool_arguments_json)}
    )


@when("the greeter procedure runs")
def step_greeter_procedure_runs(context):
    procedure_file = context.greeter_directory / "greeter.tac"
    procedure_source = GREETER_PROCEDURE_TEMPLATE.replace(
        "POLICY_BLOCK", context.greeter_policy_block
    )
    procedure_file.write_text(procedure_source)
    context.policy_log_handler = PolicyEventRecordingLogHandler()
    previous_mock_mode = os.environ.get("TACTUS_MOCK_MODE")
    os.environ["TACTUS_MOCK_MODE"] = "1"
    try:
        context.greeter_runtime = TactusRuntime(
            procedure_id="greeter",
            storage_backend=MemoryStorage(),
            hitl_handler=MockHITLHandler(),
            log_handler=context.policy_log_handler,
            source_file_path=str(procedure_file),
        )
        context.greeter_runtime.mock_manager = MockManager()
        set_current_mock_manager(context.greeter_runtime.mock_manager)
        context.greeter_runtime.mock_all_agents = True
        context.greeter_runtime.external_agent_mocks = {
            "greeter": [
                {"message": "Hello, Ryan!", "tool_calls": context.greeter_mocked_tool_calls}
            ]
        }
        context.greeter_result = asyncio.run(
            context.greeter_runtime.execute(procedure_source, format="lua")
        )
    finally:
        if previous_mock_mode is None:
            os.environ.pop("TACTUS_MOCK_MODE", None)
        else:
            os.environ["TACTUS_MOCK_MODE"] = previous_mock_mode


def recorded_policy_decisions(context):
    return [
        event
        for event in context.policy_log_handler.recorded_events
        if isinstance(event, PolicyDecisionEvent)
    ]


def invocation_count(context, tool_name):
    tool_primitive = context.greeter_runtime.tool_primitive
    if tool_primitive is None:
        return 0
    return sum(1 for tool_call in tool_primitive.get_all_calls() if tool_call.name == tool_name)


@then("the greeter run succeeds")
def step_greeter_run_succeeds(context):
    assert context.greeter_result["success"], context.greeter_result.get("error")


@then('the greeter run fails with "{expected_error_text}"')
def step_greeter_run_fails(context, expected_error_text):
    expected_error_text = expected_error_text.replace('\\"', '"')
    assert not context.greeter_result["success"]
    assert expected_error_text in context.greeter_result["error"], context.greeter_result["error"]


@then('the policy {verdict_word} {tool_name} by rule "{rule_identifier}"')
def step_policy_decided_by_rule(context, verdict_word, tool_name, rule_identifier):
    expected_verdict = {"denied": "deny", "allowed": "allow"}[verdict_word]
    matching_decisions = [
        decision
        for decision in recorded_policy_decisions(context)
        if decision.action_name == tool_name
        and decision.verdict == expected_verdict
        and rule_identifier in decision.deciding_rules
    ]
    assert matching_decisions, [
        (decision.action_name, decision.verdict, decision.deciding_rules)
        for decision in recorded_policy_decisions(context)
    ]


@then('the policy denied {tool_name} saying "{expected_reason}"')
def step_policy_denied_with_reason(context, tool_name, expected_reason):
    expected_reason = expected_reason.replace('\\"', '"')
    matching_decisions = [
        decision
        for decision in recorded_policy_decisions(context)
        if decision.action_name == tool_name
        and decision.verdict == "deny"
        and decision.reason == expected_reason
    ]
    assert matching_decisions, [
        (decision.action_name, decision.verdict, decision.reason)
        for decision in recorded_policy_decisions(context)
    ]


@then("the {tool_name} tool was not invoked")
def step_tool_not_invoked(context, tool_name):
    assert invocation_count(context, tool_name) == 0


@then("the {tool_name} tool was invoked")
def step_tool_invoked(context, tool_name):
    assert invocation_count(context, tool_name) > 0


@then("the {tool_name} tool was invoked {expected_count:d} time")
def step_tool_invoked_count(context, tool_name, expected_count):
    assert invocation_count(context, tool_name) == expected_count


@then("no policy decision was recorded")
def step_no_policy_decision(context):
    assert recorded_policy_decisions(context) == []
