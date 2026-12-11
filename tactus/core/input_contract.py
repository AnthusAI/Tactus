"""
Input contract enforcement for procedure parameters.

Turns `--param name=value` strings into typed values according to the declared
input schema and checks the result (unknown names, types, enums, required
fields) before any procedure code runs. Every problem names the field.
"""

import json
from typing import Any, Callable, Optional

BOOLEAN_TEXT_TO_VALUE = {
    "true": True,
    "yes": True,
    "y": True,
    "1": True,
    "false": False,
    "no": False,
    "n": False,
    "0": False,
}

PARAM_FLAG_EXAMPLE_BY_TYPE = {
    "string": "text",
    "number": "1.5",
    "integer": "3",
    "boolean": "true",
    "array": "'[1,2,3]'",
    "object": '\'{"key":"value"}\'',
}


class InputContractError(ValueError):
    """Raised when supplied inputs do not satisfy the declared input schema."""

    def __init__(self, problems: list[str]):
        self.problems = list(problems)
        super().__init__("\n".join(self.problems))


def extract_input_schema(
    source_content: str, report_problem: Optional[Callable[[Exception], None]] = None
) -> dict:
    """Return the declared input schema of a Lua DSL source, or {} if it cannot be read."""
    from tactus.validation import TactusValidator
    from tactus.validation.validator import ValidationMode

    try:
        validation_result = TactusValidator().validate(source_content, ValidationMode.FULL)
    except Exception as extraction_error:
        if report_problem is not None:
            report_problem(extraction_error)
        return {}
    registry = getattr(validation_result, "registry", None)
    if registry is None:
        return {}
    return dict(registry.input_schema or {})


def describe_param_flag_for_field(field_name: str, field_definition: Any) -> str:
    declared_type = "string"
    if isinstance(field_definition, dict):
        declared_type = field_definition.get("type", "string")
        enum_values = field_definition.get("enum")
        if enum_values:
            return f"--param {field_name}={enum_values[0]}"
    return f"--param {field_name}={PARAM_FLAG_EXAMPLE_BY_TYPE.get(declared_type, 'value')}"


def missing_required_inputs(input_schema: dict, supplied_values: dict) -> list[str]:
    missing_names = []
    for field_name, field_definition in input_schema.items():
        if not isinstance(field_definition, dict):
            continue
        if field_definition.get("required", False) and field_name not in supplied_values:
            if field_definition.get("default") is None:
                missing_names.append(field_name)
    return missing_names


def describe_missing_required_inputs(input_schema: dict, missing_names: list[str]) -> list[str]:
    return [
        f"Missing required input '{name}' ({input_schema[name].get('type', 'string')}). "
        f"Pass it with {describe_param_flag_for_field(name, input_schema[name])}"
        for name in missing_names
    ]


def _parse_text_as_declared_type(field_name: str, text: str, declared_type: str) -> Any:
    stripped = text.strip()
    if declared_type == "string":
        return text
    if declared_type == "boolean":
        lowered = stripped.lower()
        if lowered not in BOOLEAN_TEXT_TO_VALUE:
            raise InputContractError(
                [f"Input '{field_name}' expects a boolean (true or false), got '{text}'"]
            )
        return BOOLEAN_TEXT_TO_VALUE[lowered]
    if declared_type == "integer":
        try:
            return int(stripped)
        except ValueError:
            pass
        try:
            as_float = float(stripped)
        except ValueError:
            as_float = None
        if as_float is not None and as_float.is_integer():
            return int(as_float)
        raise InputContractError([f"Input '{field_name}' expects an integer, got '{text}'"])
    if declared_type == "number":
        try:
            return int(stripped)
        except ValueError:
            pass
        try:
            return float(stripped)
        except ValueError:
            raise InputContractError([f"Input '{field_name}' expects a number, got '{text}'"])
    if declared_type == "array":
        if stripped.startswith("["):
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError as error:
                raise InputContractError(
                    [f"Input '{field_name}' expects a JSON array, got invalid JSON: {error.msg}"]
                )
            return parsed
        if stripped.startswith("{"):
            raise InputContractError([f"Input '{field_name}' expects an array, got an object"])
        if not stripped:
            return []
        return [piece.strip() for piece in stripped.split(",")]
    if declared_type == "object":
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError as error:
            raise InputContractError(
                [f"Input '{field_name}' expects a JSON object, got invalid JSON: {error.msg}"]
            )
        if not isinstance(parsed, dict):
            raise InputContractError([f"Input '{field_name}' expects a JSON object, got '{text}'"])
        return parsed
    return text


def _parse_text_without_declared_type(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def parse_cli_parameters(parameter_texts: list[str], input_schema: dict) -> dict:
    """
    Parse `name=value` strings into typed values per the declared input schema.

    Raises InputContractError listing every malformed or unknown parameter. When the
    procedure declares no inputs, values are JSON-decoded when possible and otherwise
    kept as strings.
    """
    problems: list[str] = []
    parsed_values: dict[str, Any] = {}
    declared_names = sorted(input_schema.keys())

    for parameter_text in parameter_texts:
        if "=" not in parameter_text:
            problems.append(f"Invalid parameter '{parameter_text}': expected name=value")
            continue
        field_name, text = parameter_text.split("=", 1)
        if not input_schema:
            parsed_values[field_name] = _parse_text_without_declared_type(text)
            continue
        if field_name not in input_schema:
            problems.append(
                f"Unknown input '{field_name}'. Declared inputs: {', '.join(declared_names)}"
            )
            continue
        field_definition = input_schema[field_name]
        declared_type = (
            field_definition.get("type", "string") if isinstance(field_definition, dict) else None
        )
        try:
            if declared_type is None:
                parsed_values[field_name] = _parse_text_without_declared_type(text)
            else:
                parsed_values[field_name] = _parse_text_as_declared_type(
                    field_name, text, declared_type
                )
        except InputContractError as error:
            problems.extend(error.problems)

    if problems and input_schema:
        try:
            validate_inputs_against_schema(
                input_schema, parsed_values, require_required=False, reject_unknown=False
            )
        except InputContractError as remaining_problems_error:
            problems.extend(remaining_problems_error.problems)

    if problems:
        raise InputContractError(problems)
    return parsed_values


def _value_matches_declared_type(value: Any, declared_type: str) -> bool:
    if declared_type == "string":
        return isinstance(value, str)
    if declared_type == "boolean":
        return isinstance(value, bool)
    if declared_type == "integer":
        if isinstance(value, bool):
            return False
        return isinstance(value, int) or (isinstance(value, float) and value.is_integer())
    if declared_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if declared_type == "array":
        return isinstance(value, (list, tuple)) or (
            hasattr(value, "items") and not isinstance(value, dict)
        )
    if declared_type == "object":
        return isinstance(value, dict) or hasattr(value, "items")
    return True


def validate_inputs_against_schema(
    input_schema: dict,
    supplied_values: dict,
    *,
    require_required: bool = True,
    reject_unknown: bool = True,
    cli_hints: bool = True,
) -> dict:
    """
    Check supplied values against the declared schema and return the accepted values.

    Whole numbers supplied for integer fields are normalized to int. Raises
    InputContractError listing every problem found.
    """
    if not input_schema:
        return dict(supplied_values)

    problems: list[str] = []
    accepted_values: dict[str, Any] = {}
    declared_names = sorted(input_schema.keys())

    for field_name, value in supplied_values.items():
        if field_name not in input_schema:
            if reject_unknown:
                problems.append(
                    f"Unknown input '{field_name}'. Declared inputs: {', '.join(declared_names)}"
                )
            else:
                accepted_values[field_name] = value
            continue
        field_definition = input_schema[field_name]
        if not isinstance(field_definition, dict):
            accepted_values[field_name] = value
            continue
        declared_type = field_definition.get("type", "string")
        if not _value_matches_declared_type(value, declared_type):
            problems.append(
                f"Input '{field_name}' expects {declared_type}, got {type(value).__name__} "
                f"({value!r})"
            )
            continue
        enum_values = field_definition.get("enum")
        if enum_values and value not in list(enum_values):
            problems.append(
                f"Input '{field_name}' has invalid value '{value}'. "
                f"Allowed values: {', '.join(str(item) for item in enum_values)}"
            )
            continue
        if declared_type == "integer" and isinstance(value, float):
            value = int(value)
        accepted_values[field_name] = value

    if require_required:
        missing_names = missing_required_inputs(input_schema, supplied_values)
        if cli_hints:
            problems.extend(describe_missing_required_inputs(input_schema, missing_names))
        else:
            problems.extend(
                f"Missing required input '{name}' ({input_schema[name].get('type', 'string')})"
                for name in missing_names
            )

    if problems:
        raise InputContractError(problems)
    return accepted_values


def format_input_contract_error(
    error: InputContractError, procedure_file_name: Optional[str]
) -> str:
    heading = "Invalid inputs"
    if procedure_file_name:
        heading = f"Invalid inputs for {procedure_file_name}"
    return heading + ":\n" + "\n".join(f"  - {problem}" for problem in error.problems)
