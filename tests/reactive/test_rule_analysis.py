import textwrap

from tactus.validation.validator import TactusValidator, ValidationMode


def _validate(rules: str, inbox: str = 'Inbox { sources = {"email"} }'):
    source = f'{inbox}\n{textwrap.dedent(rules)}\nProcedure {{ mode = "reactive" }}\n'
    return TactusValidator().validate(source, ValidationMode.FULL)


def _rule(name: str, when: str = "") -> str:
    when_line = f"when = {when}," if when else ""
    return f'On.event "{name}" {{ source = "email", {when_line} handle = function(event) end }}\n'


def _rule_warnings(result):
    return [warning.message for warning in result.warnings if "On.event" in warning.message]


def test_dotted_curried_rule_declarations_are_recognised_and_checked():
    result = _validate(_rule("first", 'equals("kind", "refund")'))
    assert result.valid, [error.message for error in result.errors]
    stored_rule = result.registry.reactive_event_rules[0]
    assert stored_rule["condition_kind"] == "matcher"
    assert stored_rule["matcher"].to_dict()["op"] == "equals"


def test_rule_without_a_handler_or_with_unknown_fields_fails_validation():
    result = _validate('On.event "broken" { source = "email" }\n')
    assert not result.valid
    assert any("handle = function" in error.message for error in result.errors)
    result = _validate(
        'On.event "odd" { source = "email", wen = 1, handle = function(event) end }\n'
    )
    assert any("unknown field" in error.message for error in result.errors)


def test_both_leaf_forms_validate():
    result = _validate(
        _rule("by_name", 'contains_any_ignoring_case("subject", {"a"})')
        + _rule("by_reference", 'contains_any_ignoring_case(event.payload.email, {"b"})')
    )
    assert result.valid, [error.message for error in result.errors]
    field_names = [
        rule["matcher"].to_dict()["field"] for rule in result.registry.reactive_event_rules
    ]
    assert field_names == ["subject", "payload.email"]


def test_a_lua_comparison_in_when_fails_validation_with_guidance():
    result = _validate(_rule("eager", 'event.kind == "refund"'))
    assert not result.valid
    message = result.errors[0].message
    assert "Lua == is evaluated eagerly" in message and "equals_ignoring_case" in message


def test_eager_values_inside_combinators_fail_validation():
    for nested in ('event.kind == "x"', "event.kind", "true", 'not equals("kind", "x")'):
        result = _validate(_rule("nested", f'all_of(equals("kind", "y"), {nested})'))
        assert not result.valid, nested


def test_plain_function_conditions_validate_as_custom():
    result = _validate(_rule("custom", "function(event) return true end"))
    assert result.valid
    assert result.registry.reactive_event_rules[0]["condition_kind"] == "function"


def test_duplicate_conditions_on_one_source_warn():
    result = _validate(
        _rule("first", 'equals("kind", "refund")') + _rule("second", 'equals("kind", "refund")')
    )
    assert any('"second"' in warning and '"first"' in warning for warning in _rule_warnings(result))


def test_two_rules_with_no_condition_on_one_source_warn():
    result = _validate(_rule("first") + _rule("second"))
    assert len(_rule_warnings(result)) == 1


def test_unsatisfiable_rules_warn():
    cases = [
        'all_of(equals("kind", "a"), equals("kind", "b"))',
        'all_of(equals("kind", "a"), never(equals("kind", "a")))',
        "any_of()",
        'contains_any_ignoring_case("subject", {})',
        "never(all_of())",
        'all_of(equals_ignoring_case("kind", "A"), equals("kind", "b"))',
    ]
    for when in cases:
        warnings = _rule_warnings(_validate(_rule("dead", when)))
        assert any("can never match" in warning for warning in warnings), when


def test_satisfiable_rules_produce_no_warning():
    result = _validate(
        _rule("one", 'all_of(equals("kind", "a"), contains_any_ignoring_case("subject", {"x"}))')
    )
    assert _rule_warnings(result) == []


def test_inbox_fields_are_validated():
    for bad_inbox, fragment in [
        ('Inbox { sources = {"email"}, conflict = "some" }', "conflict"),
        ('Inbox { sources = {"email"}, when_nothing_matches = "keep" }', "when_nothing_matches"),
        ('Inbox { sources = {"email"}, dedupe_by = 3 }', "dedupe_by"),
        ('Inbox { sources = {"email"}, flavour = "x" }', "unknown field"),
        ("Inbox { sources = {} }", "sources"),
    ]:
        result = _validate(_rule("any"), inbox=bad_inbox)
        assert not result.valid, bad_inbox
        assert any(fragment in error.message for error in result.errors), bad_inbox
