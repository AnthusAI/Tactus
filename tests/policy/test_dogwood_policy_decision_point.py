import pytest

from tactus.policy.decision_point import (
    PolicyConfigurationError,
    PolicyEvent,
    RecordedPolicyEvent,
)
from tactus.policy.dogwood_decision_point import DogwoodPolicyDecisionPoint
from tactus.policy.vocabulary import PolicyToolDeclaration
from tactus.protocols.models import PolicyDecisionEvent, PolicyHistoryEvent

HELLO_WORLD_POLICY = """
@id("baseline")
permit (principal, action, resource);

@id("no_email")
forbid (principal, action == Tactus::Action::"send_email", resource);

@id("greet_only_once")
forbid (principal, action == Tactus::Action::"say_hello", resource)
when temporal { formerly within 1h Tactus::Action::"say_hello"::response{} };
"""

GREETER_TOOLS = [
    PolicyToolDeclaration(
        "say_hello", {"properties": {"name": {"type": "string"}}, "required": ["name"]}
    ),
    PolicyToolDeclaration(
        "send_email",
        {"properties": {"to": {"type": "string"}, "body": {"type": "string"}}},
    ),
    PolicyToolDeclaration("done", {"properties": {"reason": {"type": "string"}}}),
    PolicyToolDeclaration("transfer", {"properties": {"amount": {"type": "integer"}}}),
]


def build_decision_point(policy_source=HELLO_WORLD_POLICY, **overrides):
    recorded_log_events = []
    decision_point = DogwoodPolicyDecisionPoint(
        policy_source,
        GREETER_TOOLS,
        principal_identifier="hello",
        run_identifier="run-1",
        procedure_name="hello",
        event_sink=recorded_log_events.append,
        whole_seconds_clock=overrides.pop("whole_seconds_clock", lambda: 1_800_000_000),
        **overrides,
    )
    return decision_point, recorded_log_events


def tool_request(tool_name, **tool_arguments):
    return PolicyEvent("request", tool_name, "greeter", input_arguments=tool_arguments)


def tool_outcome(kind, tool_name, **tool_arguments):
    return PolicyEvent(kind, tool_name, "greeter", input_arguments=tool_arguments)


def test_hello_world_allow_deny_and_temporal_deny():
    decision_point, _ = build_decision_point()

    first_greeting = decision_point.request(tool_request("say_hello", name="Ryan"))
    decision_point.record_outcome(tool_outcome("response", "say_hello", name="Ryan"))
    email = decision_point.request(tool_request("send_email", to="a@example.com", body="hi"))
    second_greeting = decision_point.request(tool_request("say_hello", name="Ryan"))

    assert (first_greeting.allowed, first_greeting.deciding_rule_identifiers) == (
        True,
        ("baseline",),
    )
    assert email.denial_message() == "Denied by policy (author: no_email)"
    assert second_greeting.denial_message() == "Denied by policy (author: greet_only_once)"


def test_failed_call_does_not_count_as_a_response():
    decision_point, _ = build_decision_point()

    decision_point.request(tool_request("say_hello", name="Ryan"))
    decision_point.record_outcome(tool_outcome("error", "say_hello", name="Ryan"))

    assert decision_point.request(tool_request("say_hello", name="Ryan")).allowed


def test_denied_requests_are_part_of_history():
    attempts_policy = """
    @id("baseline")
    permit (principal, action, resource);
    @id("at_most_two_attempts")
    forbid (principal, action == Tactus::Action::"send_email", resource)
    when temporal {
        3 <= count for (t: Timepoint). where (
            formerly within 1h (Tactus::Action::"send_email"::request{ input.to: _ } && tp(t))
        )
    };
    """
    decision_point, _ = build_decision_point(attempts_policy)

    verdicts = [
        decision_point.request(tool_request("send_email", to="a", body="b")).verdict
        for _attempt in range(4)
    ]

    assert verdicts == ["allow", "allow", "deny", "deny"]


def test_condition_on_tool_input_decides():
    limit_policy = """
    @id("baseline")
    permit (principal, action, resource);
    @id("small_transfers_only")
    forbid (principal, action == Tactus::Action::"transfer", resource)
    when { context.input.amount > 100 };
    """
    decision_point, _ = build_decision_point(limit_policy)

    assert decision_point.request(tool_request("transfer", amount=50)).allowed
    above_limit = decision_point.request(tool_request("transfer", amount=500))
    assert above_limit.deciding_rule_identifiers == ("small_transfers_only",)


def test_rule_without_identifier_is_reported_by_position_counting_from_one():
    policy_with_unnamed_rule = """
    @id("baseline")
    permit (principal, action, resource);
    forbid (principal, action == Tactus::Action::"send_email", resource);
    """
    decision_point, _ = build_decision_point(policy_with_unnamed_rule)

    assert decision_point.rule_identifiers == ["baseline", "rule 2"]
    assert (
        decision_point.request(tool_request("send_email", to="a", body="b")).denial_message()
        == "Denied by policy (author: rule 2)"
    )


def test_nothing_permits_the_call():
    decision_point, _ = build_decision_point(
        '@id("greet") permit (principal, action == Tactus::Action::"say_hello", resource);'
    )

    denial = decision_point.request(tool_request("done", reason="finished"))

    assert denial.denial_message() == (
        'Denied by policy (author: no rule permits Tactus::Action::"done")'
    )


def test_undeclared_input_field_is_denied_without_asking_dogwood():
    decision_point, _ = build_decision_point()

    denial = decision_point.request(tool_request("say_hello", name="Ryan", cc="boss"))

    assert denial.denial_message() == (
        'Denied by policy (author: input field "cc" is not declared by the tool)'
    )


def test_omitted_optional_field_is_still_decided():
    decision_point, _ = build_decision_point()

    assert decision_point.request(tool_request("done")).allowed


def test_policy_naming_an_unknown_tool_fails_with_the_policy_line():
    misspelled_policy = HELLO_WORLD_POLICY.replace('"send_email"', '"send_emial"')

    with pytest.raises(PolicyConfigurationError) as configuration_error:
        build_decision_point(misspelled_policy, source_label="hello.tac")

    error_text = str(configuration_error.value)
    assert error_text.startswith("Policy error in hello.tac:")
    assert "line 6 of the policy" in error_text
    assert 'unrecognized action `Tactus::Action::"send_emial"`' in error_text


def test_policy_that_does_not_parse_fails():
    with pytest.raises(PolicyConfigurationError) as configuration_error:
        build_decision_point("permit (principal, action resource);")

    assert "line 1 of the policy" in str(configuration_error.value)


def test_engine_failure_denies(monkeypatch):
    decision_point, _ = build_decision_point()

    def failing_is_authorized(_dogwood_event):
        raise RuntimeError("engine broke")

    monkeypatch.setattr(decision_point, "_authorizer", type("A", (), {})())
    decision_point._authorizer.is_authorized = failing_is_authorized

    denial = decision_point.request(tool_request("say_hello", name="Ryan"))

    assert not denial.allowed
    assert denial.reason == "the policy engine could not reach a decision"


def test_timestamps_never_go_backwards_when_the_clock_does():
    clock_readings = iter([1_800_000_010, 1_800_000_000, 1_800_000_005])
    decision_point, _ = build_decision_point(whole_seconds_clock=lambda: next(clock_readings))

    for _call in range(3):
        decision_point.request(tool_request("done"))

    assert decision_point._last_timestamp == 1_800_000_010


def test_decisions_and_outcomes_are_emitted_without_tool_inputs():
    decision_point, recorded_log_events = build_decision_point()

    decision_point.request(tool_request("say_hello", name="secret-token-value"))
    decision_point.record_outcome(tool_outcome("response", "say_hello", name="secret-token-value"))
    decision_point.request(tool_request("send_email", to="a", body="b"))

    decision_event, history_event, denial_event = recorded_log_events
    assert isinstance(decision_event, PolicyDecisionEvent)
    assert (decision_event.verdict, decision_event.deciding_rules) == ("allow", ["baseline"])
    assert isinstance(history_event, PolicyHistoryEvent)
    assert (history_event.kind, history_event.action_name) == ("response", "say_hello")
    assert (denial_event.verdict, denial_event.deciding_rules, denial_event.layer) == (
        "deny",
        ["no_email"],
        "author",
    )
    assert all(
        "secret-token-value" not in log_event.model_dump_json() for log_event in recorded_log_events
    )


def test_restore_rebuilds_history_and_reports_changed_verdicts():
    decision_point, _ = build_decision_point()
    recorded_events = [
        RecordedPolicyEvent(tool_request("say_hello", name="Ryan"), 1_799_999_990, "allow"),
        RecordedPolicyEvent(tool_outcome("response", "say_hello", name="Ryan"), 1_799_999_991),
        RecordedPolicyEvent(tool_request("say_hello", name="Ryan"), 1_799_999_992, "allow"),
    ]

    verdict_mismatches = decision_point.restore(recorded_events)

    assert verdict_mismatches == ["say_hello was recorded as allow but the policy now says deny"]
    assert not decision_point.request(tool_request("say_hello", name="Ryan")).allowed


def test_declared_tools_and_built_in_actions_are_governed():
    decision_point, _ = build_decision_point()

    assert decision_point.governs_action("Tool", "say_hello")
    assert decision_point.governs_action("Model", "model.call")
    assert decision_point.governs_action("Human", "human.approve")
    assert not decision_point.governs_action("Tool", "some_mcp_tool")


STANDARD_CEDAR_POLICY = """
@id("tools_only_for_greeter")
permit (principal, action in Tactus::Action::"Tool", resource)
when { context.tactus.agent == "greeter" };

@id("any_model")
permit (principal, action in Tactus::Action::"Model", resource);

@id("small_transfers")
forbid (principal, action == Tactus::Action::"transfer", resource)
when { context.input.amount > 100 };
"""


def test_an_existing_cedar_policy_works_unchanged():
    decision_point, _ = build_decision_point(STANDARD_CEDAR_POLICY)

    small_transfer = decision_point.request(tool_request("transfer", amount=50))
    large_transfer = decision_point.request(tool_request("transfer", amount=500))
    other_agent_greeting = decision_point.request(
        PolicyEvent("request", "say_hello", "reviewer", input_arguments={"name": "Ryan"})
    )

    assert small_transfer.allowed
    assert large_transfer.deciding_rule_identifiers == ("small_transfers",)
    assert not other_agent_greeting.allowed


def test_model_response_output_is_visible_to_rules_over_history():
    token_budget_policy = """
@id("baseline")
permit (principal, action, resource);

@id("one_big_model_call")
forbid (principal, action == Tactus::Action::"model.call", resource)
when temporal {
    formerly within 1h Tactus::Action::"model.call"::response{ output.output_tokens: 5000 }
};
"""
    decision_point, _ = build_decision_point(token_budget_policy)
    model_input = {"provider": "openai", "model": "gpt-4o-mini"}

    first_call = decision_point.request(
        PolicyEvent("request", "model.call", "greeter", "Model", model_input)
    )
    decision_point.record_outcome(
        PolicyEvent(
            "response",
            "model.call",
            "greeter",
            "Model",
            model_input,
            {"input_tokens": 10, "output_tokens": 5000},
        )
    )
    second_call = decision_point.request(
        PolicyEvent("request", "model.call", "greeter", "Model", model_input)
    )

    assert first_call.allowed
    assert second_call.deciding_rule_identifiers == ("one_big_model_call",)


def test_rule_descriptions_are_added_to_denials():
    described_policy = """
@id("baseline")
permit (principal, action, resource);

@id("no_email")
@description("Email is off; use \\"say_hello\\" instead")
forbid (principal, action == Tactus::Action::"send_email", resource);
"""
    decision_point, _ = build_decision_point(described_policy)

    email = decision_point.request(tool_request("send_email", to="a", body="b"))

    assert email.denial_message() == (
        'Denied by policy (author: no_email: Email is off; use "say_hello" instead)'
    )


def test_actions_from_a_sub_procedure_can_be_added_and_history_is_kept():
    decision_point, _ = build_decision_point()
    decision_point.request(tool_request("say_hello", name="Ryan"))
    decision_point.record_outcome(tool_outcome("response", "say_hello", name="Ryan"))

    decision_point.extend_with_actions(
        [PolicyToolDeclaration("archive", {"properties": {"path": {"type": "string"}}})]
    )

    assert decision_point.request(tool_request("archive", path="a")).allowed
    assert not decision_point.request(tool_request("say_hello", name="Ryan")).allowed
