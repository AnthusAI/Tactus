import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, List

import pytest

pytest.importorskip("aws_durable_execution_sdk_python")
pytest.importorskip("aws_durable_execution_sdk_python_testing")
pytest.importorskip("dogwood")

from aws_durable_execution_sdk_python.config import Duration

from tactus.adapters.aws_durable import CheckpointRequest, build_default_operation_registry
from tactus.core.mocking import MockManager
from tactus.dspy.agent import DSPyAgentHandle
from tactus.protocols.models import HITLResponse
from tests.adapters.aws_durable.support import build_handler, run_to_completion, step_names

EXAMPLE_83 = (
    Path(__file__).resolve().parents[3] / "examples" / "83-policy-history-across-a-pause.tac"
)
FIRST_INVOCATION_TIME = 1_700_000_000
SECONDS_PER_HOUR = 3600

FIRST_TURN_MESSAGE = "Email a@example.com and b@example.com to say the report is ready."
SECOND_TURN_MESSAGE = "Now email c@example.com and d@example.com to say the report is ready."


class ControlledInvocationClock:
    """Policy clock whose time depends on how many times the handler has been invoked."""

    def __init__(self, hours_paused: float):
        self.invocations = 0
        self.hours_paused = hours_paused

    def time(self) -> float:
        paused_seconds = int(self.hours_paused * SECONDS_PER_HOUR) if self.invocations > 1 else 0
        return float(FIRST_INVOCATION_TIME + paused_seconds)


class PolicyScenario:
    def __init__(self, monkeypatch, hours_paused: float = 5):
        self.clock = ControlledInvocationClock(hours_paused)
        self.runtimes: List[Any] = []
        self.operator_policy_source = None
        self.accept_changed_policy = False
        self.author_policy_source_override = None
        monkeypatch.setattr("tactus.policy.dogwood_decision_point.time", self.clock)
        monkeypatch.setattr("tactus.policy.durable_policy_history.time", self.clock)

    def configure_runtime(self, runtime, scope):
        self.clock.invocations += 1
        self.runtimes.append(runtime)
        runtime.mock_manager = MockManager()
        runtime.external_agent_mocks = {
            "secretary": [
                {
                    "when_message": FIRST_TURN_MESSAGE,
                    "message": "Sent two.",
                    "tool_calls": [
                        {"tool": "send_email", "args": {"to": "a@example.com", "body": "1"}},
                        {"tool": "send_email", "args": {"to": "b@example.com", "body": "2"}},
                    ],
                },
                {
                    "when_message": SECOND_TURN_MESSAGE,
                    "message": "Sent the rest.",
                    "tool_calls": [
                        {"tool": "send_email", "args": {"to": "c@example.com", "body": "3"}},
                        {"tool": "send_email", "args": {"to": "d@example.com", "body": "4"}},
                    ],
                },
            ]
        }
        if self.invocations_after_pause() and self.operator_policy_source is not None:
            runtime.operator_policy_source = self.operator_policy_source
            runtime.operator_policy_source_label = "changed operator policy"
        runtime.accept_changed_policy = self.accept_changed_policy

    def invocations_after_pause(self) -> bool:
        return self.clock.invocations > 1

    def decisions_of_final_invocation(self):
        return self.runtimes[-1].policy_decision_point.decision_history


def registry_pausing_for(hours: float):
    registry = build_default_operation_registry()

    def approve_after_long_wait(execution_context: Any, request: CheckpointRequest) -> Any:
        execution_context.durable_context.wait(
            Duration.from_hours(int(hours)), name=request.step_name
        )
        return HITLResponse(value=True, responded_at=datetime.now(timezone.utc), timed_out=False)

    registry.register_prefix("hitl_", approve_after_long_wait)
    return registry


def run_example_83(scenario: PolicyScenario, hours: int = 5, **handler_options):
    handler = build_handler(
        EXAMPLE_83,
        operation_registry=registry_pausing_for(hours),
        runtime_configurator=scenario.configure_runtime,
        **handler_options,
    )
    return run_to_completion(handler, {})


def verdicts_by_rule(decisions) -> List[tuple]:
    return [
        (decision.allowed, decision.deciding_rule_identifiers)
        for decision in decisions
        if decision.action_name == "send_email"
    ]


def test_third_email_is_permitted_and_fourth_denied_after_a_pause_of_hours(monkeypatch):
    scenario = PolicyScenario(monkeypatch, hours_paused=5)

    result = run_example_83(scenario, hours=5)

    assert result.status.value == "SUCCEEDED", result.error
    assert json.loads(result.result) == {"approved": True}
    assert scenario.clock.invocations >= 2
    assert verdicts_by_rule(scenario.decisions_of_final_invocation()) == [
        (True, ("baseline",)),
        (False, ("three_emails_per_day",)),
    ]
    assert step_names(result)[0] == "policy_fingerprints_0"
    assert "00000_agent_secretary_turn" in step_names(result)


def test_restored_events_keep_their_original_timestamps_not_the_resume_time(monkeypatch):
    scenario = PolicyScenario(monkeypatch, hours_paused=25)

    result = run_example_83(scenario, hours=25)

    assert result.status.value == "SUCCEEDED", result.error
    assert verdicts_by_rule(scenario.decisions_of_final_invocation()) == [
        (True, ("baseline",)),
        (True, ("baseline",)),
    ]
    restored_timestamps = {
        recorded_event.timestamp
        for recorded_event in scenario.runtimes[-1]
        .policy_decision_point.layer_decision_points[0][1]
        .recorded_events[:4]
    }
    assert restored_timestamps == {FIRST_INVOCATION_TIME}


@pytest.fixture
def agent_turn_executions(monkeypatch):
    executions = []
    original = DSPyAgentHandle._execute_turn

    def counting_execute_turn(self, opts):
        executions.append(self.name)
        return original(self, opts)

    monkeypatch.setattr(DSPyAgentHandle, "_execute_turn", counting_execute_turn)
    return executions


def test_pre_pause_agent_turn_is_not_run_again_but_its_history_is_restored(
    monkeypatch, agent_turn_executions
):
    scenario = PolicyScenario(monkeypatch, hours_paused=5)

    result = run_example_83(scenario, hours=5)

    assert result.status.value == "SUCCEEDED", result.error
    assert agent_turn_executions == ["secretary", "secretary"]
    first_turn_step = next(
        operation
        for operation in result.operations
        if operation.name == "00000_agent_secretary_turn"
    )
    assert "__tactus_policy_delta__" in first_turn_step.result
    restored_send_emails = [
        recorded_event.event.action_name
        for recorded_event in scenario.runtimes[-1]
        .policy_decision_point.layer_decision_points[0][1]
        .recorded_events
    ]
    assert restored_send_emails.count("send_email") >= 6


CHANGED_OPERATOR_POLICY = """
@id("operator_forbids_email")
forbid (principal, action == Tactus::Action::"send_email", resource);

@id("operator_baseline")
permit (principal, action, resource);
"""


def test_changed_policy_while_paused_fails_closed(monkeypatch):
    scenario = PolicyScenario(monkeypatch, hours_paused=5)
    scenario.operator_policy_source = CHANGED_OPERATOR_POLICY

    result = run_example_83(scenario, hours=5)

    assert result.status.value == "FAILED"
    assert "policy" in result.error.message
    assert "changed while this run was paused" in result.error.message or (
        "added while this run was paused" in result.error.message
    )


def test_changed_policy_continues_when_the_operator_accepts_it(monkeypatch):
    scenario = PolicyScenario(monkeypatch, hours_paused=5)
    scenario.operator_policy_source = CHANGED_OPERATOR_POLICY
    scenario.accept_changed_policy = True

    result = run_example_83(scenario, hours=5)

    assert result.status.value == "SUCCEEDED", result.error
    assert json.loads(result.result) == {"approved": True}
    final_email_verdicts = verdicts_by_rule(scenario.decisions_of_final_invocation())
    assert len(final_email_verdicts) == 2
    assert all(not allowed for allowed, _ in final_email_verdicts)


def test_policy_history_can_be_turned_off(monkeypatch):
    scenario = PolicyScenario(monkeypatch, hours_paused=5)

    result = run_example_83(scenario, hours=5, keep_policy_history=False)

    assert not any(name.startswith("policy_fingerprints") for name in step_names(result))


class _NoScope:
    current_durable_context = None


class _NoPolicyRuntime:
    policy_decision_point = None
    policy_layer_sources = []


def test_a_denied_checkpoint_is_saved_with_its_events_and_denied_again_on_replay():
    from tactus.adapters.aws_durable.policy_history import DurablePolicyHistory
    from tactus.policy.decision_point import PolicyDecision, PolicyDeniedError
    from tactus.policy.durable_policy_history import POLICY_EVENT_RECORD_TYPE

    denied_request = {
        "record_type": POLICY_EVENT_RECORD_TYPE,
        "kind": "deny",
        "action_name": "refund",
    }
    first_invocation = DurablePolicyHistory(_NoScope(), _NoPolicyRuntime())

    def call_refund():
        first_invocation.storage.append_policy_event("proc", denied_request)
        raise PolicyDeniedError(
            PolicyDecision(allowed=False, action_name="refund", reason="refund_cap: over 100")
        )

    function_ran: List[bool] = []
    saved_result = first_invocation.wrap_checkpoint_function(call_refund, function_ran)()
    json.dumps(saved_result)  # the step result must serialize
    with pytest.raises(PolicyDeniedError) as first_denial:
        first_invocation.unwrap_checkpoint_result(saved_result, function_ran=True)

    replay = DurablePolicyHistory(_NoScope(), _NoPolicyRuntime())
    with pytest.raises(PolicyDeniedError) as replayed_denial:
        replay.unwrap_checkpoint_result(saved_result, function_ran=False)
    assert str(replayed_denial.value) == str(first_denial.value)
    assert "refund_cap" in str(replayed_denial.value)
    assert [record for _, record in replay.storage.records_since(0)] == [denied_request]
