from decimal import Decimal

import dogwood
import pytest

from tactus.policy.vocabulary import (
    PolicyToolDeclaration,
    ToolInputDoesNotMatchDeclaration,
    ToolInputHasUndeclaredField,
    build_tool_action_schema,
)

SAY_HELLO_TOOL = PolicyToolDeclaration(
    "say_hello",
    {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
)
TRANSFER_TOOL = PolicyToolDeclaration(
    "transfer",
    {
        "type": "object",
        "properties": {
            "amount": {"type": "number"},
            "count": {"type": "integer"},
            "urgent": {"type": "boolean"},
            "tags": {"type": "array", "items": {"type": "string"}},
            "payee": {"type": "object", "properties": {"account": {"type": "string"}}},
            "memo": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            "anything": {},
        },
    },
)
NO_INPUT_TOOL = PolicyToolDeclaration("ping", {"type": "object", "properties": {}})


def test_generated_schema_declares_one_action_per_tool_in_the_tool_group():
    action_schema = build_tool_action_schema([SAY_HELLO_TOOL, TRANSFER_TOOL, NO_INPUT_TOOL])

    assert dogwood.check_action_schema(action_schema)["ok"]
    authorizer = dogwood.DogwoodAuthorizer("permit (principal, action, resource);", action_schema)
    assert set(authorizer.actions) == {
        "Tactus::Action::Tool",
        "Tactus::Action::McpTool",
        "Tactus::Action::Model",
        "Tactus::Action::Decision",
        "Tactus::Action::Procedure",
        "Tactus::Action::Human",
        "Tactus::Action::File",
        "Tactus::Action::Web",
        "Tactus::Action::Host",
        "Tactus::Action::Environment",
        "Tactus::Action::Command",
        "Tactus::Action::PythonFunction",
        "Tactus::Action::Event",
        "Tactus::Action::Timer",
        "Tactus::Action::Outbox",
        "Tactus::Action::say_hello",
        "Tactus::Action::transfer",
        "Tactus::Action::ping",
    }


def test_generated_schema_lets_a_policy_name_typed_input_fields():
    action_schema = build_tool_action_schema([TRANSFER_TOOL])
    policy_naming_typed_fields = """
    forbid (principal, action == Tactus::Action::"transfer", resource)
    when { context.input.amount.greaterThan(decimal("10.5")) && context.input.count > 2
           && context.input.urgent && context.input.tags.contains("x")
           && context.input.payee.account == "a" && context.input.memo == "m"
           && context.input.anything == "null" };
    """

    assert dogwood.validate(policy_naming_typed_fields, action_schema)["passed"]


def test_tool_with_no_inputs_has_no_input_record():
    assert NO_INPUT_TOOL.policy_input_record_for({}) is None
    assert "input:" not in build_tool_action_schema([NO_INPUT_TOOL]).split('"ping"')[1]


def test_omitted_optional_fields_read_as_empty_values():
    policy_input_record = TRANSFER_TOOL.policy_input_record_for({"count": 3})

    assert policy_input_record == {
        "amount": Decimal("0.0000"),
        "count": 3,
        "urgent": False,
        "tags": [],
        "payee": {"account": ""},
        "memo": "",
        "anything": "null",
    }


def test_numbers_become_four_place_decimals_and_loose_fields_become_json_text():
    policy_input_record = TRANSFER_TOOL.policy_input_record_for(
        {"amount": 12.3457, "anything": {"b": 1, "a": [2]}}
    )

    assert policy_input_record["amount"] == Decimal("12.3457")
    assert policy_input_record["anything"] == '{"a": [2], "b": 1}'
    assert TRANSFER_TOOL.policy_input_record_for({"anything": "plain"})["anything"] == "plain"


def test_undeclared_input_field_is_rejected():
    with pytest.raises(ToolInputHasUndeclaredField) as rejection:
        SAY_HELLO_TOOL.policy_input_record_for({"name": "Ryan", "cc": "x"})

    assert str(rejection.value) == 'input field "cc" is not declared by the tool'


def test_undeclared_input_on_a_tool_without_inputs_is_rejected():
    with pytest.raises(ToolInputHasUndeclaredField):
        NO_INPUT_TOOL.policy_input_record_for({"surprise": 1})


def test_wrongly_typed_input_is_rejected():
    with pytest.raises(ToolInputDoesNotMatchDeclaration):
        TRANSFER_TOOL.policy_input_record_for({"count": "three"})


def test_reactive_actions_are_built_in_with_their_declared_input_fields():
    from tactus.policy.vocabulary import built_in_action_declarations

    action_schema = build_tool_action_schema(built_in_action_declarations())
    reactive_policy = """
    forbid (principal, action == Tactus::Action::"outbox.send", resource)
    when { context.input.channel == "email" && context.input.to == "a" && context.input.id == "i"
           && context.input.subject == "s" && context.input.body_length > 100 };
    forbid (principal, action == Tactus::Action::"event.receive", resource)
    when { context.input.source == "x" && context.input.kind == "k" && context.input.id == "i" };
    forbid (principal, action == Tactus::Action::"timer.fire", resource)
    when { context.input.name == "digest" && context.input.kind == "silence" };
    forbid (principal, action in Tactus::Action::"Outbox", resource)
    when temporal { formerly within 1h Tactus::Action::"event.receive"::response{} };
    """
    assert dogwood.validate(reactive_policy, action_schema)["passed"]
