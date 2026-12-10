import textwrap

import pytest

from tactus.adapters.memory import MemoryStorage
from tactus.core.registry import RegistryBuilder
from tactus.core.runtime import TactusRuntime
from tactus.reactive.event_inbox import InMemoryEventInbox
from tactus.reactive.event_loop import ReactiveSessionState
from tactus.validation.validator import TactusValidator, ValidationMode


def _validate(source: str):
    return TactusValidator().validate(textwrap.dedent(source).strip(), ValidationMode.FULL)


VALID_REACTIVE_SOURCE = """
Inbox { sources = {"email"} }
On.event "refunds" {
    source = "email",
    handle = function(event) end
}
Procedure { mode = "reactive" }
"""


def test_reactive_procedure_without_a_body_function_validates():
    result = _validate(VALID_REACTIVE_SOURCE)
    assert result.valid, [error.message for error in result.errors]
    assert result.registry.procedure_mode == "reactive"
    assert result.registry.reactive_inbox_config["sources"] == ["email"]
    assert [rule["name"] for rule in result.registry.reactive_event_rules] == ["refunds"]


def test_a_standard_procedure_still_defaults_to_standard_mode():
    result = _validate("""
        Procedure {
            function(input) return {} end
        }
        """)
    assert result.valid
    assert result.registry.procedure_mode == "standard"


def test_inbox_and_rules_without_reactive_mode_fail_validation():
    result = _validate("""
        Inbox { sources = {"email"} }
        Procedure { function(input) return {} end }
        """)
    assert not result.valid
    assert any('mode = "reactive"' in error.message for error in result.errors)


def test_reactive_mode_without_an_inbox_fails_validation():
    result = _validate('Procedure { mode = "reactive" }')
    assert not result.valid
    assert any("requires an Inbox" in error.message for error in result.errors)


def test_a_rule_listening_to_an_undeclared_source_fails_validation():
    result = _validate("""
        Inbox { sources = {"email"} }
        On.event "wrong" { source = "sms", handle = function(event) end }
        Procedure { mode = "reactive" }
        """)
    assert not result.valid
    assert any("not in Inbox sources" in error.message for error in result.errors)


def test_an_unknown_procedure_mode_fails_validation():
    result = _validate('Procedure { mode = "sideways" }')
    assert not result.valid
    assert any("sideways" in error.message for error in result.errors)


def test_duplicate_rule_names_fail_validation():
    result = _validate("""
        Inbox { sources = {"email"} }
        On.event "same" { source = "email", handle = function(event) end }
        On.event "same" { source = "email", handle = function(event) end }
        Procedure { mode = "reactive" }
        """)
    assert not result.valid
    assert any("more than once" in error.message for error in result.errors)


def test_two_inbox_declarations_fail_validation():
    result = _validate("""
        Inbox { sources = {"email"} }
        Inbox { sources = {"sms"} }
        Procedure { mode = "reactive" }
        """)
    assert not result.valid
    assert any("exactly one Inbox" in error.message for error in result.errors)


def test_registry_builder_records_mode_inbox_and_rules_in_declaration_order():
    builder = RegistryBuilder()
    builder.register_procedure_mode("reactive")
    builder.register_reactive_inbox({"sources": ["email"]})
    for rule_name in ("first", "second"):
        builder.register_reactive_event_rule(
            {"name": rule_name, "source": "email", "when": None, "handle": lambda event: None}
        )
    result = builder.validate()
    assert result.valid
    assert [rule["name"] for rule in result.registry.reactive_event_rules] == ["first", "second"]


@pytest.mark.asyncio
async def test_runtime_parse_accepts_a_reactive_procedure_without_a_body():
    registry_source = textwrap.dedent(VALID_REACTIVE_SOURCE).strip()
    session_state = ReactiveSessionState(inbox=InMemoryEventInbox())
    session_state.request_stop()
    runtime = TactusRuntime(
        procedure_id="declaration_parse_test",
        storage_backend=MemoryStorage(),
        reactive_session_state=session_state,
    )
    result = await runtime.execute(registry_source, context={}, format="lua")
    assert result["success"] is True
    assert result["result"]["handled_event_count"] == 0


@pytest.mark.asyncio
async def test_runtime_rejects_a_boolean_where_a_when_function_is_expected():
    source = """
Inbox { sources = {"email"} }
On.event "eager" { source = "email", when = (1 == 1), handle = function(event) end }
Procedure { mode = "reactive" }
"""
    runtime = TactusRuntime(procedure_id="eager_boolean_test", storage_backend=MemoryStorage())
    result = await runtime.execute(source, context={}, format="lua")
    assert result["success"] is False
    assert "Lua boolean" in result["error"] or "Lua ==" in result["error"]
