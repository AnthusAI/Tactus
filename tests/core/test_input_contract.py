import pytest

from tactus.core.input_contract import (
    InputContractError,
    extract_input_schema,
    format_input_contract_error,
    missing_required_inputs,
    parse_cli_parameters,
    validate_inputs_against_schema,
)

SCHEMA = {
    "color": {"type": "string", "required": True, "enum": ["red", "green"]},
    "count": {"type": "integer", "required": False, "default": 1},
    "ratio": {"type": "number", "required": False},
    "flag": {"type": "boolean", "required": False},
    "tags": {"type": "array", "required": False},
    "config": {"type": "object", "required": False},
}


def test_parse_coerces_each_declared_type():
    parsed = parse_cli_parameters(
        [
            "color=red",
            "count=4",
            "ratio=2.5",
            "flag=yes",
            "tags=a, b",
            'config={"k": 1}',
        ],
        SCHEMA,
    )
    assert parsed == {
        "color": "red",
        "count": 4,
        "ratio": 2.5,
        "flag": True,
        "tags": ["a", "b"],
        "config": {"k": 1},
    }


def test_parse_keeps_numeric_text_as_string_for_string_fields():
    assert parse_cli_parameters(["color=007"], SCHEMA) == {"color": "007"}


def test_parse_accepts_json_array():
    assert parse_cli_parameters(["tags=[1,2,3]"], SCHEMA) == {"tags": [1, 2, 3]}


@pytest.mark.parametrize(
    "parameter,expected_fragment",
    [
        ("count=abc", "Input 'count' expects an integer"),
        ("count=1.5", "Input 'count' expects an integer"),
        ("ratio=abc", "Input 'ratio' expects a number"),
        ("flag=maybe", "Input 'flag' expects a boolean"),
        ("tags=[1", "Input 'tags' expects a JSON array"),
        ('tags={"a":1}', "Input 'tags' expects an array"),
        ("config=nope", "Input 'config' expects a JSON object"),
        ("config=[1]", "Input 'config' expects a JSON object"),
        ("bogus=1", "Unknown input 'bogus'. Declared inputs: color, config, count"),
        ("novalue", "expected name=value"),
    ],
)
def test_parse_rejects_bad_values_naming_the_field(parameter, expected_fragment):
    with pytest.raises(InputContractError) as raised:
        parse_cli_parameters([parameter], SCHEMA)
    assert expected_fragment in str(raised.value)


def test_parse_reports_every_problem_at_once():
    with pytest.raises(InputContractError) as raised:
        parse_cli_parameters(["count=abc", "flag=maybe", "bogus=1"], SCHEMA)
    assert len(raised.value.problems) == 3


def test_parse_without_declared_inputs_decodes_json_when_possible():
    assert parse_cli_parameters(["a=1", "b=text", "c=[1]"], {}) == {"a": 1, "b": "text", "c": [1]}


def test_validate_rejects_enum_violation_and_names_allowed_values():
    with pytest.raises(InputContractError) as raised:
        validate_inputs_against_schema(SCHEMA, {"color": "blue"})
    assert "Input 'color' has invalid value 'blue'. Allowed values: red, green" in str(raised.value)


def test_validate_requires_required_inputs_with_param_hint():
    with pytest.raises(InputContractError) as raised:
        validate_inputs_against_schema(SCHEMA, {})
    assert "Missing required input 'color' (string). Pass it with --param color=red" in str(
        raised.value
    )


def test_validate_can_skip_required_check():
    assert validate_inputs_against_schema(SCHEMA, {}, require_required=False) == {}


def test_validate_normalizes_whole_float_for_integer_field():
    accepted = validate_inputs_against_schema(SCHEMA, {"color": "red", "count": 3.0})
    assert accepted["count"] == 3 and isinstance(accepted["count"], int)


def test_validate_rejects_bool_for_number_and_integer():
    with pytest.raises(InputContractError):
        validate_inputs_against_schema(SCHEMA, {"color": "red", "count": True})
    with pytest.raises(InputContractError):
        validate_inputs_against_schema(SCHEMA, {"color": "red", "ratio": True})


def test_validate_can_allow_unknown_inputs_without_cli_hints():
    accepted = validate_inputs_against_schema(
        SCHEMA, {"extra": 1}, reject_unknown=False, cli_hints=False, require_required=False
    )
    assert accepted == {"extra": 1}
    with pytest.raises(InputContractError) as raised:
        validate_inputs_against_schema(SCHEMA, {}, cli_hints=False)
    assert "--param" not in str(raised.value)


def test_missing_required_inputs_ignores_fields_with_defaults():
    schema = {"a": {"type": "string", "required": True, "default": "x"}}
    assert missing_required_inputs(schema, {}) == []


def test_format_error_lists_each_problem():
    message = format_input_contract_error(InputContractError(["one", "two"]), "x.tac")
    assert message == "Invalid inputs for x.tac:\n  - one\n  - two"


def test_extract_input_schema_reads_declared_inputs():
    source = (
        "Procedure { input = { n = field.integer{required = true} },"
        " function(input) return {} end }"
    )
    assert extract_input_schema(source)["n"]["type"] == "integer"


def test_extract_input_schema_reports_failures_and_returns_empty(monkeypatch):
    class ExplodingValidator:
        def validate(self, *_arguments):
            raise ValueError("boom")

    monkeypatch.setattr("tactus.validation.TactusValidator", ExplodingValidator)
    problems = []
    assert extract_input_schema("anything", problems.append) == {}
    assert len(problems) == 1


def test_every_bad_parameter_is_reported_together_including_enum_violations():
    from tactus.core.input_contract import InputContractError, parse_cli_parameters

    input_schema = {
        "n": {"type": "integer"},
        "color": {"type": "string", "enum": ["red", "green", "blue"]},
    }
    with pytest.raises(InputContractError) as raised_error:
        parse_cli_parameters(["n=abc", "color=purple"], input_schema)
    joined_problems = "\n".join(raised_error.value.problems)
    assert "Input 'n' expects an integer" in joined_problems
    assert "Input 'color' has invalid value 'purple'" in joined_problems
