import asyncio
import json
import logging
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

SUPPORT_PROCEDURE_TEMPLATE = textwrap.dedent("""
    local done = require("tactus.tools.done")

    support = Agent {
        provider = "openai",
        model = "gpt-4o-mini",
        system_prompt = "Refund the order, then call done.",
        tools = { done },
        inline_tools = {
            {
                name = "refund",
                description = "Refund an order",
                input = {
                    order_id = field.string{required = true},
                    amount = field.number{required = true}
                },
                handler = function(arguments)
                    return "Refunded " .. arguments.amount .. " on order " .. arguments.order_id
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
        output = { summary = field.string{required = true} },
        function(input)
            local result = support()
            return { summary = tostring(result.output) }
        end
    }
    """)


class RecordingLogHandler:
    def __init__(self):
        self.recorded_events = []

    def log(self, event):
        self.recorded_events.append(event)


class PolicyWarningCollector(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.WARNING)
        self.warning_messages = []

    def emit(self, record):
        self.warning_messages.append(record.getMessage())


@given("a support procedure with the tools refund, send_email and done")
def step_support_procedure(context):
    context.support_directory = Path(tempfile.mkdtemp(prefix="tactus_operator_policy_"))
    context.support_policy_block = ""
    context.support_mocked_tool_calls = []
    context.support_operator_policy_source = None
    context.support_operator_policy_file = None


@given("the author's policy is:")
def step_author_policy(context):
    context.support_policy_block = "Policy([[\n" + context.text + "\n]])"


@given("the operator's policy, passed through the Python API, is:")
def step_operator_policy_text(context):
    context.support_operator_policy_source = context.text or None


@given('an operator policy file "{operator_policy_file_name}" containing:')
def step_operator_policy_file(context, operator_policy_file_name):
    operator_policy_path = context.support_directory / operator_policy_file_name
    operator_policy_path.write_text(context.text)


@given('the runtime is given the operator policy file "{operator_policy_file_name}"')
def step_runtime_given_operator_policy_file(context, operator_policy_file_name):
    context.support_operator_policy_file = context.support_directory / operator_policy_file_name


@given("the support agent will call {tool_name} with {tool_arguments_json}")
def step_support_will_call(context, tool_name, tool_arguments_json):
    context.support_mocked_tool_calls.append(
        {"tool": tool_name, "args": json.loads(tool_arguments_json)}
    )


@when("the support procedure runs")
def step_support_procedure_runs(context):
    procedure_file = context.support_directory / "support.tac"
    procedure_source = SUPPORT_PROCEDURE_TEMPLATE.replace(
        "POLICY_BLOCK", context.support_policy_block
    )
    procedure_file.write_text(procedure_source)
    context.support_log_handler = RecordingLogHandler()
    context.support_warning_collector = PolicyWarningCollector()
    policy_logger = logging.getLogger("tactus.policy")
    policy_logger.addHandler(context.support_warning_collector)
    previous_mock_mode = os.environ.get("TACTUS_MOCK_MODE")
    os.environ["TACTUS_MOCK_MODE"] = "1"
    try:
        context.support_runtime = TactusRuntime(
            procedure_id="support",
            storage_backend=MemoryStorage(),
            hitl_handler=MockHITLHandler(),
            log_handler=context.support_log_handler,
            source_file_path=str(procedure_file),
            operator_policy_source=context.support_operator_policy_source,
            operator_policy_file=context.support_operator_policy_file,
        )
        context.support_runtime.mock_manager = MockManager()
        set_current_mock_manager(context.support_runtime.mock_manager)
        context.support_runtime.mock_all_agents = True
        context.support_runtime.external_agent_mocks = {
            "support": [{"message": "Done.", "tool_calls": context.support_mocked_tool_calls}]
        }
        context.support_result = asyncio.run(
            context.support_runtime.execute(procedure_source, format="lua")
        )
    finally:
        policy_logger.removeHandler(context.support_warning_collector)
        if previous_mock_mode is None:
            os.environ.pop("TACTUS_MOCK_MODE", None)
        else:
            os.environ["TACTUS_MOCK_MODE"] = previous_mock_mode


def support_policy_decisions(context, tool_name):
    return [
        event
        for event in context.support_log_handler.recorded_events
        if isinstance(event, PolicyDecisionEvent) and event.action_name == tool_name
    ]


def support_invocation_count(context, tool_name):
    tool_primitive = context.support_runtime.tool_primitive
    if tool_primitive is None:
        return 0
    return sum(1 for tool_call in tool_primitive.get_all_calls() if tool_call.name == tool_name)


def summarize_decisions(decisions):
    return [
        (
            decision.action_name,
            decision.verdict,
            [
                (layer.layer, layer.verdict, layer.deciding_rules, layer.reason)
                for layer in decision.layer_decisions
            ],
        )
        for decision in decisions
    ]


@then("the support run succeeds")
def step_support_run_succeeds(context):
    assert context.support_result["success"], context.support_result.get("error")


@then('the support run fails with "{expected_error_text}"')
def step_support_run_fails(context, expected_error_text):
    expected_error_text = expected_error_text.replace('\\"', '"')
    assert not context.support_result["success"]
    assert expected_error_text in context.support_result["error"], context.support_result["error"]


@then("the {tool_name} tool ran {expected_count:d} time")
def step_support_tool_ran(context, tool_name, expected_count):
    assert support_invocation_count(context, tool_name) == expected_count, support_invocation_count(
        context, tool_name
    )


@then(
    'call {call_number:d} to {tool_name} was {verdict_word} by the {layer} layer\'s rule "{rule}"'
)
def step_call_decided_by_layer_rule(context, call_number, tool_name, verdict_word, layer, rule):
    expected_verdict = {"denied": "deny", "allowed": "allow"}[verdict_word]
    decisions = support_policy_decisions(context, tool_name)
    assert len(decisions) >= call_number, summarize_decisions(decisions)
    layer_decisions = [
        layer_decision
        for layer_decision in decisions[call_number - 1].layer_decisions
        if layer_decision.layer == layer
    ]
    assert layer_decisions, summarize_decisions(decisions)
    assert layer_decisions[0].verdict == expected_verdict, summarize_decisions(decisions)
    assert rule in layer_decisions[0].deciding_rules, summarize_decisions(decisions)


@then("call {call_number:d} to {tool_name} was {verdict_word} overall")
def step_call_decided_overall(context, call_number, tool_name, verdict_word):
    expected_verdict = {"denied": "deny", "allowed": "allow"}[verdict_word]
    decisions = support_policy_decisions(context, tool_name)
    assert len(decisions) >= call_number, summarize_decisions(decisions)
    assert decisions[call_number - 1].verdict == expected_verdict, summarize_decisions(decisions)


@then("call {call_number:d} to {tool_name} has a decision from only the {layer} layer")
def step_call_has_only_layer(context, call_number, tool_name, layer):
    decisions = support_policy_decisions(context, tool_name)
    assert len(decisions) >= call_number, summarize_decisions(decisions)
    assert [
        layer_decision.layer for layer_decision in decisions[call_number - 1].layer_decisions
    ] == [layer], summarize_decisions(decisions)


@then('the decision on call {call_number:d} to {tool_name} reads "{expected_message}"')
def step_decision_message(context, call_number, tool_name, expected_message):
    expected_message = expected_message.replace('\\"', '"')
    decisions = support_policy_decisions(context, tool_name)
    assert len(decisions) >= call_number, summarize_decisions(decisions)
    assert decisions[call_number - 1].message == expected_message, decisions[
        call_number - 1
    ].message


@then('a policy warning says "{expected_warning}"')
def step_policy_warning(context, expected_warning):
    warnings = context.support_warning_collector.warning_messages
    assert any(expected_warning in warning for warning in warnings), warnings


@given("the author's Policy block is removed")
def step_author_policy_removed(context):
    context.support_policy_block = ""
