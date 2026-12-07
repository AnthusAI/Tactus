from types import SimpleNamespace

from tactus.dspy.agent import DSPyAgentHandle
from tactus.policy.dogwood_decision_point import DogwoodPolicyDecisionPoint
from tactus.policy.vocabulary import PolicyToolDeclaration
from tactus.primitives.tool import ToolPrimitive

GREETER_POLICY = """
@id("baseline")
permit (principal, action, resource);

@id("no_email")
forbid (principal, action == Tactus::Action::"send_email", resource);

@id("no_finishing")
forbid (principal, action == Tactus::Action::"done", resource)
when { context.input.reason == "blocked" };

@id("greet_only_once")
forbid (principal, action == Tactus::Action::"say_hello", resource)
when temporal { formerly within 1h Tactus::Action::"say_hello"::response{} };
"""


def greeter_decision_point():
    return DogwoodPolicyDecisionPoint(
        GREETER_POLICY,
        [
            PolicyToolDeclaration("say_hello", {"properties": {"name": {"type": "string"}}}),
            PolicyToolDeclaration(
                "send_email",
                {"properties": {"to": {"type": "string"}, "body": {"type": "string"}}},
            ),
            PolicyToolDeclaration("done", {"properties": {"reason": {"type": "string"}}}),
        ],
        principal_identifier="hello",
        run_identifier="run-1",
        procedure_name="hello",
    )


def tool_call(call_identifier, tool_name, **tool_arguments):
    return {
        "id": call_identifier,
        "type": "function",
        "function": {"name": tool_name, "arguments": tool_arguments},
    }


def make_greeter(monkeypatch, decision_point=None):
    monkeypatch.setattr(DSPyAgentHandle, "_build_module", lambda self: SimpleNamespace())
    agent = DSPyAgentHandle(name="greeter", model=None)
    agent.policy_decision_point = decision_point
    agent._tool_primitive = ToolPrimitive()
    executed_tool_calls = []
    monkeypatch.setattr(
        agent,
        "_execute_tool",
        lambda tool_name, tool_args: executed_tool_calls.append(tool_name) or f"ran {tool_name}",
    )
    return agent, executed_tool_calls


def run_tool_calls(agent, *tool_calls):
    new_messages = []
    outcome = agent._execute_assistant_tool_calls(
        {"role": "assistant", "tool_calls": list(tool_calls)}, new_messages
    )
    return outcome, new_messages


def test_denied_tool_is_not_invoked_and_the_agent_reads_the_rule(monkeypatch):
    agent, executed_tool_calls = make_greeter(monkeypatch, greeter_decision_point())

    _, new_messages = run_tool_calls(
        agent,
        tool_call("c1", "greeter_say_hello", name="Ryan"),
        tool_call("c2", "greeter_send_email", to="a@example.com", body="hi"),
        tool_call("c3", "greeter_say_hello", name="Ryan"),
    )

    assert executed_tool_calls == ["greeter_say_hello"]
    assert [message["content"] for message in new_messages] == [
        "ran greeter_say_hello",
        "Denied by policy (author: no_email)",
        "Denied by policy (author: greet_only_once)",
    ]
    assert agent._history.get()[-1]["content"] == "Denied by policy (author: greet_only_once)"
    assert agent._tool_primitive.called("say_hello")
    assert not agent._tool_primitive.called("send_email")
    assert [
        (decision["tool"], decision["verdict"], decision["deciding_rules"])
        for decision in agent._tool_primitive._policy_decisions
    ] == [
        ("say_hello", "allow", ["baseline"]),
        ("send_email", "deny", ["no_email"]),
        ("say_hello", "deny", ["greet_only_once"]),
    ]


def test_denied_done_does_not_end_the_turn(monkeypatch):
    agent, executed_tool_calls = make_greeter(monkeypatch, greeter_decision_point())

    blocked_outcome, _ = run_tool_calls(agent, tool_call("c1", "done", reason="blocked"))
    allowed_outcome, _ = run_tool_calls(agent, tool_call("c2", "done", reason="finished"))

    assert not blocked_outcome.terminal_done_called
    assert allowed_outcome.terminal_done_called
    assert executed_tool_calls == ["done"]


def test_tool_the_policy_does_not_know_runs_ungoverned(monkeypatch):
    agent, executed_tool_calls = make_greeter(monkeypatch, greeter_decision_point())

    run_tool_calls(agent, tool_call("c1", "filesystem_read_file", path="/tmp/x"))

    assert executed_tool_calls == ["filesystem_read_file"]
    assert agent._tool_primitive._policy_decisions == []


def test_agent_without_policy_is_unchanged(monkeypatch):
    agent, executed_tool_calls = make_greeter(monkeypatch, None)

    run_tool_calls(
        agent,
        tool_call("c1", "send_email", to="a", body="b"),
        tool_call("c2", "send_email", to="a", body="b"),
    )

    assert executed_tool_calls == ["send_email", "send_email"]


def test_mocked_tool_calls_go_through_the_policy(monkeypatch):
    agent, _ = make_greeter(monkeypatch, greeter_decision_point())
    monkeypatch.setattr(
        agent,
        "_wrap_as_result",
        lambda wrapped, usage, cost: SimpleNamespace(value=wrapped),
    )

    agent._wrap_mock_response(
        {
            "response": "Hello",
            "tool_calls": [
                {"tool": "say_hello", "args": {"name": "Ryan"}},
                {"tool": "send_email", "args": {"to": "a", "body": "b"}},
                {"tool": "say_hello", "args": {"name": "Ryan"}},
                {"tool": "done", "args": {"reason": "Greeted"}},
            ],
        },
        {},
    )

    assert [call.name for call in agent._tool_primitive.get_all_calls()] == ["say_hello", "done"]
    assert [
        decision["verdict"] for decision in agent._tool_primitive.policy_decisions_for("say_hello")
    ] == ["allow", "deny"]
