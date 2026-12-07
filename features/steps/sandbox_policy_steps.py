import asyncio
import tempfile
import uuid
from pathlib import Path
from unittest.mock import patch

from behave import given, then, when
from typer.testing import CliRunner

from tactus.broker.server import _BaseBrokerServer
from tactus.policy.sandbox_setup import build_sandbox_policy_decision_point
from tactus.policy.vocabulary import VALID_POLICY_ACTION_NAMES
from tactus.sandbox.config import SandboxConfig
from tactus.sandbox.container_runner import ContainerRunner


class RecordingChatBackend:
    async def chat(self, **chat_arguments):
        from types import SimpleNamespace

        message = SimpleNamespace(content="ok", tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


class RecordingMcpManager:
    async def call_tool(self, server_name, tool_name, tool_arguments):
        return {"server": server_name, "tool": tool_name}

    async def list_tools(self, server_name):
        return []

    async def aclose(self):
        return None


def _write_policy_file(context, policy_text):
    policy_directory = Path(tempfile.mkdtemp(prefix="tactus-policy-"))
    policy_file_path = policy_directory / "policy.yaml"
    policy_file_path.write_text(policy_text, encoding="utf-8")
    context.policy_file_path = policy_file_path
    return policy_file_path


def _build_broker(context, policy_file_path):
    context.recorded_run_events = []
    context.broker_responses = []
    policy_decision_point = build_sandbox_policy_decision_point(
        policy_file_path=str(policy_file_path) if policy_file_path else None,
        policy_history_directory=None,
        registered_host_tool_names=frozenset({"host.ping", "host.echo"}),
        event_handler=context.recorded_run_events.append,
        run_identifier="bdd-run",
        procedure_identifier="bdd-procedure",
    )
    context.sandbox_broker = _BaseBrokerServer(
        openai_backend=RecordingChatBackend(),
        mcp_manager=RecordingMcpManager(),
        event_handler=context.recorded_run_events.append,
        policy_decision_point=policy_decision_point,
    )


def _send_broker_request(context, broker_method, broker_params):
    response_events = []

    async def write_event(event):
        response_events.append(event)

    request_payload = {"id": uuid.uuid4().hex, "method": broker_method, "params": broker_params}
    asyncio.run(context.sandbox_broker._dispatch_request(request_payload, write_event))
    context.broker_responses.append(response_events)
    context.last_broker_response = response_events[-1]


@given("a sandbox broker with no policy file")
def step_sandbox_broker_without_policy(context):
    _build_broker(context, None)


@given("a sandbox broker with the policy")
@given("a sandbox broker with the policy:")
def step_sandbox_broker_with_policy(context):
    _build_broker(context, _write_policy_file(context, context.text))


@given("a policy file containing")
@given("a policy file containing:")
def step_policy_file_containing(context):
    _write_policy_file(context, context.text)


@when('the procedure calls the host tool "{tool_name}"')
def step_call_host_tool(context, tool_name):
    _send_broker_request(context, "tool.call", {"name": tool_name, "args": {"value": 1}})


@when('the procedure calls the MCP tool "{tool_name}" on server "{server_name}"')
def step_call_mcp_tool(context, tool_name, server_name):
    _send_broker_request(
        context, "mcp.call_tool", {"server": server_name, "name": tool_name, "args": {}}
    )


@when('an agent takes a turn with the model "{model_name}"')
def step_agent_turn(context, model_name):
    _send_broker_request(
        context,
        "llm.chat",
        {"model": model_name, "messages": [{"role": "user", "content": "hi"}]},
    )


@then("the broker call succeeds")
def step_broker_call_succeeds(context):
    assert context.last_broker_response["event"] == "done", context.last_broker_response


@then('the broker call fails with error type "{error_type}"')
def step_broker_call_fails(context, error_type):
    assert context.last_broker_response["event"] == "error", context.last_broker_response
    assert context.last_broker_response["error"]["type"] == error_type, context.last_broker_response


@then('the error carries the rule "{rule_identifier}" described as "{rule_description}"')
def step_error_carries_rule_with_description(context, rule_identifier, rule_description):
    error_payload = context.last_broker_response["error"]
    assert error_payload["rule_id"] == rule_identifier, error_payload
    assert error_payload["rule_description"] == rule_description, error_payload
    assert rule_identifier in error_payload["message"]


@then('the error carries the rule "{rule_identifier}"')
def step_error_carries_rule(context, rule_identifier):
    assert context.last_broker_response["error"]["rule_id"] == rule_identifier


@when("a sandboxed run starts with that policy")
def step_sandboxed_run_starts(context):
    runner = ContainerRunner(
        SandboxConfig(enabled=True, policy_file=str(context.policy_file_path)),
        broker_mcp_servers={},
    )
    context.spawned_container_commands = []

    async def record_container_spawn(*command, **_options):
        context.spawned_container_commands.append(command)
        raise AssertionError("the container must not start")

    with (
        patch.object(ContainerRunner, "_ensure_sandbox_up_to_date", lambda *_a, **_k: None),
        patch("asyncio.create_subprocess_exec", record_container_spawn),
    ):
        context.sandbox_run_result = asyncio.run(
            runner.run(source="return {}", source_file_path=None)
        )


@then("the run fails before the procedure executes")
def step_run_fails_before_execution(context):
    assert context.sandbox_run_result.status.value == "error", context.sandbox_run_result
    assert context.spawned_container_commands == []
    assert context.sandbox_run_result.error_type == "PolicyConfigurationError"


@then("the run error mentions the policy file and line {line_number:d}")
def step_run_error_mentions_location(context, line_number):
    run_error = context.sandbox_run_result.error
    assert f"{context.policy_file_path}:{line_number}" in run_error, run_error


@then("the run error lists the valid actions")
def step_run_error_lists_actions(context):
    run_error = context.sandbox_run_result.error
    for action_name in VALID_POLICY_ACTION_NAMES:
        assert action_name in run_error, run_error


@when("the operator runs sandbox policy validation")
def step_operator_validates_policy(context):
    from tactus.cli.app import app

    context.validation_result = CliRunner().invoke(
        app, ["sandbox", "validate-policy", str(context.policy_file_path)]
    )


@then("the validation reports the policy is valid")
def step_validation_valid(context):
    assert context.validation_result.exit_code == 0, context.validation_result.output
    assert "Policy is valid" in context.validation_result.output


@then("the validation reports the policy is invalid")
def step_validation_invalid(context):
    assert context.validation_result.exit_code != 0, context.validation_result.output
    assert "Invalid policy" in context.validation_result.output


def _policy_decision_events(context):
    return [
        event
        for event in context.recorded_run_events
        if event.get("event_type") == "policy.decision"
    ]


@then(
    'the run\'s events include a "{decision}" decision for "{action}" on "{resource}" '
    'by rule "{rule_identifier}"'
)
def step_events_include_decision_with_rule(context, decision, action, resource, rule_identifier):
    assert any(
        event["decision"] == decision
        and event["action"] == action
        and event["resource"]["id"] == resource
        and event["rule_id"] == rule_identifier
        for event in _policy_decision_events(context)
    ), _policy_decision_events(context)


@then('the run\'s events include a "{decision}" decision for "{action}" on "{resource}"')
def step_events_include_decision(context, decision, action, resource):
    assert any(
        event["decision"] == decision
        and event["action"] == action
        and event["resource"]["id"] == resource
        for event in _policy_decision_events(context)
    ), _policy_decision_events(context)


@then('the run\'s events include exactly one decision for each of "{action_list}"')
def step_events_one_decision_each(context, action_list):
    expected_actions = [action_name.strip() for action_name in action_list.split(",")]
    recorded_actions = [event["action"] for event in _policy_decision_events(context)]
    assert sorted(recorded_actions) == sorted(expected_actions), recorded_actions
