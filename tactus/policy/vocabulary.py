"""
The stable names that Tactus policies are written against, and the mapping from
Tactus tool declarations onto a Dogwood action schema.

Every name here is part of the policy language surface: changing one breaks
policies that users have written. See docs/POLICY_VOCABULARY.md.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any, Mapping, Optional

POLICY_NAMESPACE = "Tactus"
TOOL_ACTION_GROUP = "Tool"
RESERVED_ACTION_GROUPS = (
    TOOL_ACTION_GROUP,
    "McpTool",
    "Model",
    "Procedure",
    "Human",
    "File",
    "Web",
    "Host",
)
PRINCIPAL_ENTITY_TYPE = "Principal"
RUN_ENTITY_TYPE = "Run"
AUTHOR_POLICY_LAYER = "author"
OPERATOR_POLICY_LAYER = "operator"
POLICY_LAYERS_IN_REPORTING_ORDER = (OPERATOR_POLICY_LAYER, AUTHOR_POLICY_LAYER)

REQUEST_EVENT_KIND = "request"
RESPONSE_EVENT_KIND = "response"
ERROR_EVENT_KIND = "error"

CEDAR_DECIMAL_PLACES = Decimal("0.0001")


def qualified_action_identifier(action_name: str) -> str:
    return f"{POLICY_NAMESPACE}::Action::{action_name}"


def qualified_entity_type(entity_type_name: str) -> str:
    return f"{POLICY_NAMESPACE}::{entity_type_name}"


def cedar_string_literal(text: str) -> str:
    return json.dumps(text)


class PolicyFieldType:
    def cedar_type_text(self) -> str:
        raise NotImplementedError

    def policy_value_for(self, value: Any) -> Any:
        raise NotImplementedError

    def policy_value_when_absent(self) -> Any:
        raise NotImplementedError


class StringPolicyFieldType(PolicyFieldType):
    def cedar_type_text(self) -> str:
        return "String"

    def policy_value_for(self, value: Any) -> Any:
        return value if isinstance(value, str) else str(value)

    def policy_value_when_absent(self) -> Any:
        return ""


class IntegerPolicyFieldType(PolicyFieldType):
    def cedar_type_text(self) -> str:
        return "Long"

    def policy_value_for(self, value: Any) -> Any:
        if isinstance(value, bool):
            raise ToolInputDoesNotMatchDeclaration(f"expected an integer, got {value!r}")
        if isinstance(value, float) and value.is_integer():
            return int(value)
        if isinstance(value, int):
            return value
        raise ToolInputDoesNotMatchDeclaration(f"expected an integer, got {value!r}")

    def policy_value_when_absent(self) -> Any:
        return 0


class NumberPolicyFieldType(PolicyFieldType):
    def cedar_type_text(self) -> str:
        return "decimal"

    def policy_value_for(self, value: Any) -> Any:
        if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
            raise ToolInputDoesNotMatchDeclaration(f"expected a number, got {value!r}")
        return Decimal(str(value)).quantize(CEDAR_DECIMAL_PLACES, rounding=ROUND_HALF_EVEN)

    def policy_value_when_absent(self) -> Any:
        return Decimal("0").quantize(CEDAR_DECIMAL_PLACES)


class BooleanPolicyFieldType(PolicyFieldType):
    def cedar_type_text(self) -> str:
        return "Bool"

    def policy_value_for(self, value: Any) -> Any:
        if not isinstance(value, bool):
            raise ToolInputDoesNotMatchDeclaration(f"expected a boolean, got {value!r}")
        return value

    def policy_value_when_absent(self) -> Any:
        return False


class JsonTextPolicyFieldType(PolicyFieldType):
    def cedar_type_text(self) -> str:
        return "String"

    def policy_value_for(self, value: Any) -> Any:
        if isinstance(value, str):
            return value
        return json.dumps(value, sort_keys=True, default=str)

    def policy_value_when_absent(self) -> Any:
        return "null"


@dataclass(frozen=True)
class SetPolicyFieldType(PolicyFieldType):
    element_type: PolicyFieldType

    def cedar_type_text(self) -> str:
        return f"Set<{self.element_type.cedar_type_text()}>"

    def policy_value_for(self, value: Any) -> Any:
        if not isinstance(value, (list, tuple)):
            raise ToolInputDoesNotMatchDeclaration(f"expected a list, got {value!r}")
        return [self.element_type.policy_value_for(element) for element in value]

    def policy_value_when_absent(self) -> Any:
        return []


@dataclass(frozen=True)
class RecordPolicyFieldType(PolicyFieldType):
    field_types: Mapping[str, PolicyFieldType]

    def cedar_type_text(self) -> str:
        if not self.field_types:
            return "{ }"
        rendered_fields = ", ".join(
            f"{cedar_string_literal(field_name)}: {field_type.cedar_type_text()}"
            for field_name, field_type in sorted(self.field_types.items())
        )
        return "{ " + rendered_fields + " }"

    def policy_value_for(self, value: Any) -> Any:
        if not isinstance(value, Mapping):
            raise ToolInputDoesNotMatchDeclaration(f"expected an object, got {value!r}")
        undeclared_field_names = sorted(set(value) - set(self.field_types))
        if undeclared_field_names:
            raise ToolInputHasUndeclaredField(undeclared_field_names[0])
        return {
            field_name: (
                field_type.policy_value_for(value[field_name])
                if value.get(field_name) is not None
                else field_type.policy_value_when_absent()
            )
            for field_name, field_type in self.field_types.items()
        }

    def policy_value_when_absent(self) -> Any:
        return {
            field_name: field_type.policy_value_when_absent()
            for field_name, field_type in self.field_types.items()
        }


class ToolInputDoesNotMatchDeclaration(ValueError):
    pass


class ToolInputHasUndeclaredField(ToolInputDoesNotMatchDeclaration):
    def __init__(self, undeclared_field_name: str):
        self.undeclared_field_name = undeclared_field_name
        super().__init__(f'input field "{undeclared_field_name}" is not declared by the tool')


def policy_field_type_for_json_schema(property_schema: Any) -> PolicyFieldType:
    if not isinstance(property_schema, Mapping):
        return JsonTextPolicyFieldType()
    declared_type = property_schema.get("type")
    if isinstance(declared_type, list):
        non_null_types = [type_name for type_name in declared_type if type_name != "null"]
        declared_type = non_null_types[0] if len(non_null_types) == 1 else None
    if declared_type is None:
        nullable_alternatives = [
            alternative
            for alternative in property_schema.get("anyOf", [])
            if not (isinstance(alternative, Mapping) and alternative.get("type") == "null")
        ]
        if len(nullable_alternatives) == 1:
            return policy_field_type_for_json_schema(nullable_alternatives[0])
    if declared_type == "string":
        return StringPolicyFieldType()
    if declared_type == "integer":
        return IntegerPolicyFieldType()
    if declared_type == "number":
        return NumberPolicyFieldType()
    if declared_type == "boolean":
        return BooleanPolicyFieldType()
    if declared_type == "array" and isinstance(property_schema.get("items"), Mapping):
        return SetPolicyFieldType(policy_field_type_for_json_schema(property_schema["items"]))
    if declared_type == "object" and isinstance(property_schema.get("properties"), Mapping):
        nested_properties = property_schema["properties"]
        if nested_properties:
            return RecordPolicyFieldType(
                {
                    nested_field_name: policy_field_type_for_json_schema(nested_field_schema)
                    for nested_field_name, nested_field_schema in nested_properties.items()
                }
            )
    return JsonTextPolicyFieldType()


@dataclass(frozen=True)
class PolicyToolDeclaration:
    name: str
    input_json_schema: Mapping[str, Any] = field(default_factory=dict)

    @property
    def input_record_type(self) -> Optional[RecordPolicyFieldType]:
        input_properties = self.input_json_schema.get("properties")
        if not isinstance(input_properties, Mapping) or not input_properties:
            return None
        return RecordPolicyFieldType(
            {
                input_field_name: policy_field_type_for_json_schema(input_field_schema)
                for input_field_name, input_field_schema in input_properties.items()
            }
        )

    def policy_input_record_for(self, tool_arguments: Mapping[str, Any]) -> Optional[dict]:
        input_record_type = self.input_record_type
        if input_record_type is None:
            if tool_arguments:
                raise ToolInputHasUndeclaredField(sorted(tool_arguments)[0])
            return None
        return input_record_type.policy_value_for(tool_arguments or {})


TACTUS_CONTEXT_TYPE_NAME = "TactusContext"
SYSTEM_CONTEXT_TYPE_NAME = "SystemContext"


def build_tool_action_schema(tool_declarations: list[PolicyToolDeclaration]) -> str:
    applies_to_clause = f"principal: [{PRINCIPAL_ENTITY_TYPE}], resource: [{RUN_ENTITY_TYPE}]"
    shared_context_fields = (
        f"tactus: {TACTUS_CONTEXT_TYPE_NAME}, system: {SYSTEM_CONTEXT_TYPE_NAME}"
    )
    schema_lines = [
        f"namespace {POLICY_NAMESPACE} {{",
        f"  type {SYSTEM_CONTEXT_TYPE_NAME} = {{ now: datetime }};",
        f"  type {TACTUS_CONTEXT_TYPE_NAME} = "
        "{ agent: String, procedure: String, depth: Long };",
        f"  entity {PRINCIPAL_ENTITY_TYPE};",
        f"  entity {RUN_ENTITY_TYPE};",
        f"  action {cedar_string_literal(TOOL_ACTION_GROUP)} appliesTo {{ "
        f"{applies_to_clause}, context: {{ {shared_context_fields} }} }};",
    ]
    for tool_declaration in sorted(tool_declarations, key=lambda declaration: declaration.name):
        input_record_type = tool_declaration.input_record_type
        input_context_field = (
            f"input: {input_record_type.cedar_type_text()}, " if input_record_type else ""
        )
        schema_lines.append(
            f"  action {cedar_string_literal(tool_declaration.name)} "
            f"in [Action::{cedar_string_literal(TOOL_ACTION_GROUP)}] appliesTo {{ "
            f"{applies_to_clause}, context: {{ {input_context_field}{shared_context_fields} }} }};"
        )
    schema_lines.append("}")
    return "\n".join(schema_lines) + "\n"
