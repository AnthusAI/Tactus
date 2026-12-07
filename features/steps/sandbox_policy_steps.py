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
    assert context.sandbox_run_result.error_type in (
        "PolicyConfigurationError",
        "PolicyEngineUnavailableError",
    ), context.sandbox_run_result.error_type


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


SLACK_POST_CAP_POLICY_TEMPLATE = """
engine: cedar
history:
  counts:
    slack_posts_last_ten_minutes:
      action: egress.request
      resource: {destination: slack, method: POST}
      window_seconds: 600
cedar:
  policies: |
    @id("egress-allowed")
    permit(principal, action == Action::"egress.request", resource);

    @id("slack-post-cap")
    @description("At most 3 Slack posts per 10 minutes")
    forbid(principal, action == Action::"egress.request", resource)
    when { resource.destination == "slack" && resource.method == "POST"
           && context.history.slack_posts_last_ten_minutes >= 3 };
"""

EXFILTRATION_POLICY_TEMPLATE = """
engine: cedar
history:
  once:
    sensitive_tool_called:
      action: tool.call
      resource: {tool: SENSITIVE_TOOL_NAME}
cedar:
  policies: |
    @id("everything-allowed")
    permit(principal, action, resource);

    @id("no-exfiltration-after-secrets")
    @description("No outbound posts once secrets were read")
    forbid(principal, action == Action::"egress.request", resource)
    when { resource.method == "POST" && context.history.sensitive_tool_called };
"""


class AdjustableClock:
    def __init__(self):
        self.now_epoch_seconds = 1_700_000_000.0

    def __call__(self):
        return self.now_epoch_seconds


def _skip_scenario_unless_cedar_extra_installed(context) -> bool:
    import importlib.util

    if importlib.util.find_spec("cedarpy") is None:
        context.scenario.skip("the tactus[cedar] extra is not installed")
        return True
    return False


def _build_history_decision_point(context, policy_text, *, durable):
    if _skip_scenario_unless_cedar_extra_installed(context):
        return
    from tactus.policy.decision_point import PolicyDecisionPoint
    from tactus.policy.engine_registry import build_policy_engine
    from tactus.policy.history import FilePolicyHistoryStore, PolicyActionHistory
    from tactus.policy.policy_file import load_policy_document_from_path

    policy_file_path = _write_policy_file(context, policy_text)
    context.policy_engine = build_policy_engine(load_policy_document_from_path(policy_file_path))
    context.policy_clock = AdjustableClock()
    context.policy_history_store = (
        FilePolicyHistoryStore(policy_file_path.parent / "history") if durable else None
    )
    context.policy_run_identifier = "bdd-history-run"
    context.policy_decision_point = PolicyDecisionPoint(
        context.policy_engine,
        run_identifier=context.policy_run_identifier,
        procedure_identifier="bdd-procedure",
        history_store=context.policy_history_store,
        history=(
            context.policy_history_store.load(
                context.policy_run_identifier, clock=context.policy_clock
            )
            if durable
            else PolicyActionHistory(clock=context.policy_clock)
        ),
    )
    context.completed_post_request_identifiers = []


def _attempt_slack_post(context, destination_name, *, upstream_succeeds=True):
    from tactus.policy.engine import PolicyDeniedError
    from tactus.policy.vocabulary import build_egress_request_policy_request

    post_request = build_egress_request_policy_request(
        destination_name=destination_name,
        host=f"{destination_name}.example.com",
        method="POST",
        path="/api/messages",
    )
    broker_request_identifier = uuid.uuid4().hex
    try:
        context.policy_decision_point.authorize(
            post_request, broker_request_identifier=broker_request_identifier
        )
    except PolicyDeniedError as policy_denied_error:
        return policy_denied_error.policy_decision
    context.policy_decision_point.record_action_outcome(
        post_request,
        broker_request_identifier=broker_request_identifier,
        succeeded=upstream_succeeds,
    )
    if upstream_succeeds:
        context.completed_post_request_identifiers.append((broker_request_identifier, post_request))
    return None


@given("a sandbox broker with the Cedar policy")
@given("a sandbox broker with the Cedar policy:")
def step_sandbox_broker_with_cedar_policy(context):
    if _skip_scenario_unless_cedar_extra_installed(context):
        return
    indented_cedar_policies = "\n".join(f"    {line}" for line in context.text.splitlines())
    policy_text = f"engine: cedar\ncedar:\n  policies: |\n{indented_cedar_policies}\n"
    _build_broker(context, _write_policy_file(context, policy_text))


@given("the Cedar extra is not installed")
def step_cedar_extra_not_installed(context):
    import builtins

    real_import = builtins.__import__

    def import_without_cedarpy(name, *arguments, **keyword_arguments):
        if name == "cedarpy" or name.startswith("cedarpy."):
            raise ImportError("No module named 'cedarpy'")
        return real_import(name, *arguments, **keyword_arguments)

    import_patch = patch.object(builtins, "__import__", import_without_cedarpy)
    import_patch.start()
    context.add_cleanup(import_patch.stop)


@then('the run error names the extra "{extra_name}"')
def step_run_error_names_extra(context, extra_name):
    assert extra_name in context.sandbox_run_result.error, context.sandbox_run_result.error


@given("Tactus with only its core dependencies importable")
def step_core_dependencies_only(context):
    context.core_only_probe_script = """
import asyncio, builtins, sys
real_import = builtins.__import__
def import_without_cedarpy(name, *arguments, **keyword_arguments):
    if name == "cedarpy" or name.startswith("cedarpy."):
        raise ImportError("cedarpy is not installed")
    return real_import(name, *arguments, **keyword_arguments)
builtins.__import__ = import_without_cedarpy
from tactus.broker.server import _BaseBrokerServer
broker = _BaseBrokerServer(broker_mcp_servers={})
responses = []
async def write_event(event):
    responses.append(event)
asyncio.run(broker._dispatch_request(
    {"id": "probe", "method": "tool.call", "params": {"name": "host.echo", "args": {}}},
    write_event,
))
print(responses[-1]["event"], "cedarpy" in sys.modules)
"""


@when("a procedure with the built-in engine makes a host tool call")
def step_builtin_engine_host_tool_call(context):
    import subprocess
    import sys

    context.core_only_probe = subprocess.run(
        [sys.executable, "-c", context.core_only_probe_script],
        capture_output=True,
        text=True,
        timeout=120,
    )


@then("the call succeeds and no Cedar package is imported")
def step_call_succeeds_without_cedar(context):
    probe = context.core_only_probe
    assert probe.returncode == 0, probe.stderr
    assert probe.stdout.strip().splitlines()[-1] == "done False", probe.stdout


@given("a policy decision point with the Cedar policy capping slack posts at 3 per 10 minutes")
def step_decision_point_with_cap(context):
    _build_history_decision_point(context, SLACK_POST_CAP_POLICY_TEMPLATE, durable=False)


@given(
    "a durable policy decision point with the Cedar policy capping slack posts at 3 per 10 minutes"
)
def step_durable_decision_point_with_cap(context):
    _build_history_decision_point(context, SLACK_POST_CAP_POLICY_TEMPLATE, durable=True)


@given('a policy decision point with the Cedar policy forbidding posts after "{tool_name}"')
def step_decision_point_with_exfiltration_rule(context, tool_name):
    _build_history_decision_point(
        context,
        EXFILTRATION_POLICY_TEMPLATE.replace("SENSITIVE_TOOL_NAME", tool_name),
        durable=False,
    )


@given('sandboxed code makes {post_count:d} posts to "{destination_name}" within the window')
@given('sandboxed code has made {post_count:d} posts to "{destination_name}" within the window')
@when('sandboxed code makes {post_count:d} posts to "{destination_name}" within the window')
@when('sandboxed code makes {post_count:d} post to "{destination_name}" within the window')
def step_make_posts(context, post_count, destination_name):
    context.post_denials = [
        _attempt_slack_post(context, destination_name) for _ in range(post_count)
    ]


@given('the destination rejected {post_count:d} posts to "{destination_name}" with an error')
def step_rejected_posts(context, post_count, destination_name):
    for _ in range(post_count):
        assert _attempt_slack_post(context, destination_name, upstream_succeeds=False) is None


@given('the tool "{tool_name}" has been called successfully')
def step_tool_called_successfully(context, tool_name):
    from tactus.policy.vocabulary import build_tool_call_policy_request

    tool_request = build_tool_call_policy_request(tool_name=tool_name)
    context.policy_decision_point.authorize(tool_request, broker_request_identifier="tool-call")
    context.policy_decision_point.record_action_outcome(
        tool_request, broker_request_identifier="tool-call", succeeded=True
    )


@when("10 minutes pass")
def step_ten_minutes_pass(context):
    context.policy_clock.now_epoch_seconds += 601


@then("the first {permitted_count:d} posts are permitted")
def step_first_posts_permitted(context, permitted_count):
    assert context.post_denials[:permitted_count] == [None] * permitted_count, context.post_denials


@then(
    'post {post_number:d} is denied by rule "{rule_identifier}" described as "{rule_description}"'
)
def step_post_denied_by_rule(context, post_number, rule_identifier, rule_description):
    denial = context.post_denials[post_number - 1]
    assert denial is not None, context.post_denials
    assert denial.rule_identifier == rule_identifier, denial
    assert denial.rule_description == rule_description, denial


@when("the procedure suspends for approval and later resumes within the window")
def step_suspend_and_resume(context):
    from tactus.policy.decision_point import PolicyDecisionPoint

    context.policy_clock.now_epoch_seconds += 120
    context.policy_decision_point = PolicyDecisionPoint(
        context.policy_engine,
        run_identifier=context.policy_run_identifier,
        history_store=context.policy_history_store,
        history=context.policy_history_store.load(
            context.policy_run_identifier, clock=context.policy_clock
        ),
    )


@when("the procedure resumes and the completed posts are reported again")
def step_resume_and_replay(context):
    step_suspend_and_resume(context)
    for broker_request_identifier, post_request in context.completed_post_request_identifiers:
        context.policy_decision_point.record_action_outcome(
            post_request, broker_request_identifier=broker_request_identifier, succeeded=True
        )
    step_suspend_and_resume(context)


@then("the rebuilt history counts {post_count:d} posts")
def step_rebuilt_history_counts(context, post_count):
    history_facts = context.policy_decision_point.history.compute_history_facts(
        context.policy_engine.history_queries()
    )
    assert history_facts["slack_posts_last_ten_minutes"] == post_count, history_facts
