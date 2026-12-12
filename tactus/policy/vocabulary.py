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
MCP_TOOL_ACTION_GROUP = "McpTool"
MODEL_ACTION_GROUP = "Model"
DECISION_ACTION_GROUP = "Decision"
PROCEDURE_ACTION_GROUP = "Procedure"
HUMAN_ACTION_GROUP = "Human"
FILE_ACTION_GROUP = "File"
WEB_ACTION_GROUP = "Web"
HOST_ACTION_GROUP = "Host"
ENVIRONMENT_ACTION_GROUP = "Environment"
COMMAND_ACTION_GROUP = "Command"
PYTHON_FUNCTION_ACTION_GROUP = "PythonFunction"
EVENT_ACTION_GROUP = "Event"
TIMER_ACTION_GROUP = "Timer"
OUTBOX_ACTION_GROUP = "Outbox"
RESERVED_ACTION_GROUPS = (
    TOOL_ACTION_GROUP,
    MCP_TOOL_ACTION_GROUP,
    MODEL_ACTION_GROUP,
    DECISION_ACTION_GROUP,
    PROCEDURE_ACTION_GROUP,
    HUMAN_ACTION_GROUP,
    FILE_ACTION_GROUP,
    WEB_ACTION_GROUP,
    HOST_ACTION_GROUP,
    ENVIRONMENT_ACTION_GROUP,
    COMMAND_ACTION_GROUP,
    PYTHON_FUNCTION_ACTION_GROUP,
    EVENT_ACTION_GROUP,
    TIMER_ACTION_GROUP,
    OUTBOX_ACTION_GROUP,
)
DECLARED_ACTION_GROUPS = RESERVED_ACTION_GROUPS
OPERATOR_PERMIT_REQUIRED_ACTION_GROUPS = (COMMAND_ACTION_GROUP, PYTHON_FUNCTION_ACTION_GROUP)

MODEL_CALL_ACTION = "model.call"
MODEL_PREDICT_ACTION = "model.predict"
PROCEDURE_CALL_ACTION = "procedure.call"
FILE_READ_ACTION = "file.read"
FILE_WRITE_ACTION = "file.write"
WEB_ACTIONS = ("web.search", "web.synthesize", "web.research")
HOST_CALL_ACTION = "host.call"
ENVIRONMENT_READ_ACTION = "env.read"
EVENT_RECEIVE_ACTION = "event.receive"
TIMER_FIRE_ACTION = "timer.fire"
OUTBOX_SEND_ACTION = "outbox.send"
HUMAN_INTERACTION_KINDS = (
    "approve",
    "input",
    "review",
    "select",
    "inputs",
    "multiple",
    "notify",
    "escalate",
    "upload",
    "custom",
)


def mcp_server_action_group(server_name: str) -> str:
    return f"mcp.{server_name}"


def human_interaction_action(interaction_kind: str) -> str:
    return f"human.{interaction_kind}"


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
        exact_value = Decimal(str(value))
        if not exact_value.is_finite():
            raise ToolInputDoesNotMatchDeclaration(f"expected a finite number, got {value!r}")
        policy_value = exact_value.quantize(CEDAR_DECIMAL_PLACES, rounding=ROUND_HALF_EVEN)
        if policy_value != exact_value:
            raise ToolInputDoesNotMatchDeclaration(
                f"number {value!r} has more than 4 decimal places, so the policy engine "
                "cannot compare it exactly; round it before calling the tool"
            )
        return policy_value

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


def record_type_for_json_schema(json_schema: Mapping[str, Any]) -> Optional[RecordPolicyFieldType]:
    declared_properties = json_schema.get("properties") if json_schema else None
    if not isinstance(declared_properties, Mapping) or not declared_properties:
        return None
    return RecordPolicyFieldType(
        {
            field_name: policy_field_type_for_json_schema(field_schema)
            for field_name, field_schema in declared_properties.items()
        }
    )


@dataclass(frozen=True)
class PolicyToolDeclaration:
    name: str
    input_json_schema: Mapping[str, Any] = field(default_factory=dict)
    action_groups: tuple[str, ...] = (TOOL_ACTION_GROUP,)
    output_json_schema: Mapping[str, Any] = field(default_factory=dict)

    @property
    def primary_action_group(self) -> str:
        for action_group in self.action_groups:
            if action_group in DECLARED_ACTION_GROUPS:
                return action_group
        return self.action_groups[0]

    @property
    def input_record_type(self) -> Optional[RecordPolicyFieldType]:
        return record_type_for_json_schema(self.input_json_schema)

    @property
    def output_record_type(self) -> Optional[RecordPolicyFieldType]:
        return record_type_for_json_schema(self.output_json_schema)

    def policy_output_record_for(self, output_values: Mapping[str, Any]) -> Optional[dict]:
        output_record_type = self.output_record_type
        if output_record_type is None:
            return None
        declared_output_values = {
            field_name: field_value
            for field_name, field_value in (output_values or {}).items()
            if field_name in output_record_type.field_types
        }
        return output_record_type.policy_value_for(declared_output_values)

    @property
    def accepts_any_arguments(self) -> bool:
        additional_properties = (self.input_json_schema or {}).get("additionalProperties")
        return additional_properties is True or isinstance(additional_properties, Mapping)

    def policy_input_record_for(self, tool_arguments: Mapping[str, Any]) -> Optional[dict]:
        input_record_type = self.input_record_type
        tool_arguments = tool_arguments or {}
        if input_record_type is not None and self.accepts_any_arguments:
            tool_arguments = {
                argument_name: argument_value
                for argument_name, argument_value in tool_arguments.items()
                if argument_name in input_record_type.field_types
            }
        if input_record_type is None:
            if tool_arguments and not self.accepts_any_arguments:
                raise ToolInputHasUndeclaredField(sorted(tool_arguments)[0])
            return None
        return input_record_type.policy_value_for(tool_arguments)


TACTUS_CONTEXT_TYPE_NAME = "TactusContext"
SYSTEM_CONTEXT_TYPE_NAME = "SystemContext"


def string_fields_schema(*field_names: str) -> dict[str, Any]:
    return {"properties": {field_name: {"type": "string"} for field_name in field_names}}


def built_in_action_declarations() -> list[PolicyToolDeclaration]:
    built_in_declarations = [
        PolicyToolDeclaration(
            MODEL_CALL_ACTION,
            string_fields_schema("provider", "model"),
            (MODEL_ACTION_GROUP,),
            {
                "properties": {
                    "input_tokens": {"type": "integer"},
                    "output_tokens": {"type": "integer"},
                }
            },
        ),
        PolicyToolDeclaration(
            PROCEDURE_CALL_ACTION, string_fields_schema("name"), (PROCEDURE_ACTION_GROUP,)
        ),
        PolicyToolDeclaration(
            MODEL_PREDICT_ACTION, string_fields_schema("name", "type"), (MODEL_ACTION_GROUP,)
        ),
        PolicyToolDeclaration(FILE_READ_ACTION, string_fields_schema("path"), (FILE_ACTION_GROUP,)),
        PolicyToolDeclaration(
            FILE_WRITE_ACTION, string_fields_schema("path"), (FILE_ACTION_GROUP,)
        ),
        PolicyToolDeclaration(HOST_CALL_ACTION, string_fields_schema("name"), (HOST_ACTION_GROUP,)),
        PolicyToolDeclaration(
            ENVIRONMENT_READ_ACTION, string_fields_schema("name"), (ENVIRONMENT_ACTION_GROUP,)
        ),
        PolicyToolDeclaration(
            EVENT_RECEIVE_ACTION,
            string_fields_schema("source", "kind", "id"),
            (EVENT_ACTION_GROUP,),
        ),
        PolicyToolDeclaration(
            TIMER_FIRE_ACTION, string_fields_schema("name", "kind"), (TIMER_ACTION_GROUP,)
        ),
        PolicyToolDeclaration(
            OUTBOX_SEND_ACTION,
            {
                "properties": {
                    "channel": {"type": "string"},
                    "id": {"type": "string"},
                    "to": {"type": "string"},
                    "subject": {"type": "string"},
                    "body_length": {"type": "integer"},
                },
                "additionalProperties": True,
            },
            (OUTBOX_ACTION_GROUP,),
        ),
        *[
            PolicyToolDeclaration(
                web_action, string_fields_schema("provider", "query"), (WEB_ACTION_GROUP,)
            )
            for web_action in WEB_ACTIONS
        ],
    ]
    human_outputs_by_kind = {
        "approve": {"properties": {"approved": {"type": "boolean"}}},
        "review": {"properties": {"decision": {"type": "string"}}},
    }
    for interaction_kind in HUMAN_INTERACTION_KINDS:
        built_in_declarations.append(
            PolicyToolDeclaration(
                human_interaction_action(interaction_kind),
                string_fields_schema("message"),
                (HUMAN_ACTION_GROUP,),
                human_outputs_by_kind.get(interaction_kind, {}),
            )
        )
    return built_in_declarations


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
    ]

    def group_action_line(group_name: str, membership: str) -> str:
        return (
            f"  action {cedar_string_literal(group_name)}{membership} appliesTo {{ "
            f"{applies_to_clause}, context: {{ {shared_context_fields} }} }};"
        )

    for declared_action_group in DECLARED_ACTION_GROUPS:
        schema_lines.append(group_action_line(declared_action_group, ""))
    mcp_server_groups = sorted(
        {
            action_group
            for tool_declaration in tool_declarations
            for action_group in tool_declaration.action_groups
            if action_group not in DECLARED_ACTION_GROUPS
        }
    )
    for mcp_server_group in mcp_server_groups:
        schema_lines.append(
            group_action_line(
                mcp_server_group,
                f" in [Action::{cedar_string_literal(MCP_TOOL_ACTION_GROUP)}]",
            )
        )
    for tool_declaration in sorted(tool_declarations, key=lambda declaration: declaration.name):
        input_record_type = tool_declaration.input_record_type
        output_record_type = tool_declaration.output_record_type
        input_context_field = (
            f"input: {input_record_type.cedar_type_text()}, " if input_record_type else ""
        )
        output_context_field = (
            f"output?: {output_record_type.cedar_type_text()}, " if output_record_type else ""
        )
        group_memberships = ", ".join(
            f"Action::{cedar_string_literal(action_group)}"
            for action_group in tool_declaration.action_groups
        )
        schema_lines.append(
            f"  action {cedar_string_literal(tool_declaration.name)} "
            f"in [{group_memberships}] appliesTo {{ "
            f"{applies_to_clause}, context: {{ {input_context_field}{output_context_field}"
            f"{shared_context_fields} }} }};"
        )
    schema_lines.append("}")
    return "\n".join(schema_lines) + "\n"
