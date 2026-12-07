"""
Builds the author-layer decision point for a run and hands it to every agent.

The action schema comes from the tools the agents can actually call, read from
their toolsets after setup, so policy names the same tools the model sees.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Iterable, Mapping, Optional

from tactus.policy.vocabulary import (
    JsonTextPolicyFieldType,
    PolicyToolDeclaration,
    RecordPolicyFieldType,
)

logger = logging.getLogger(__name__)


def tool_declarations_from_agent_toolsets(agents: Iterable[Any]) -> list[PolicyToolDeclaration]:
    tool_declarations_by_name: dict[str, PolicyToolDeclaration] = {}
    for agent in agents:
        normalize_tool_name: Callable[[str], str] = getattr(
            agent, "_normalize_tool_name", lambda tool_name: tool_name
        )
        for toolset in getattr(agent, "toolsets", None) or []:
            toolset_tools = getattr(toolset, "tools", None)
            if not isinstance(toolset_tools, Mapping):
                continue
            for pydantic_tool in toolset_tools.values():
                function_schema = getattr(pydantic_tool, "function_schema", None)
                input_json_schema = getattr(function_schema, "json_schema", None)
                if not isinstance(input_json_schema, Mapping):
                    input_json_schema = {}
                action_name = normalize_tool_name(pydantic_tool.name)
                existing_declaration = tool_declarations_by_name.get(action_name)
                if existing_declaration is None:
                    tool_declarations_by_name[action_name] = PolicyToolDeclaration(
                        name=action_name, input_json_schema=input_json_schema
                    )
                elif dict(existing_declaration.input_json_schema) != dict(input_json_schema):
                    logger.warning(
                        "[POLICY] Tool %r is declared with different inputs by more than one "
                        "agent; policy uses the first declaration",
                        action_name,
                    )
    return list(tool_declarations_by_name.values())


def input_fields_seen_as_json_text(tool_declaration: PolicyToolDeclaration) -> list[str]:
    input_record_type = tool_declaration.input_record_type
    if not isinstance(input_record_type, RecordPolicyFieldType):
        return []
    return sorted(
        input_field_name
        for input_field_name, input_field_type in input_record_type.field_types.items()
        if isinstance(input_field_type, JsonTextPolicyFieldType)
    )


def warn_about_loosely_typed_tool_inputs(tool_declarations: list[PolicyToolDeclaration]) -> None:
    for tool_declaration in tool_declarations:
        loosely_typed_field_names = input_fields_seen_as_json_text(tool_declaration)
        if loosely_typed_field_names:
            logger.warning(
                "[POLICY] Tool %r declares no type for input %s; a policy sees %s as JSON text "
                "and can compare it only as a string",
                tool_declaration.name,
                ", ".join(loosely_typed_field_names),
                "it" if len(loosely_typed_field_names) == 1 else "them",
            )


def install_author_policy_on_agents(
    *,
    policy_source: str,
    agents: Mapping[str, Any],
    procedure_name: str,
    run_identifier: str,
    call_depth: int,
    source_label: str,
    event_sink: Optional[Callable[[Any], None]],
    procedure_identifier_for_events: Optional[str],
) -> Any:
    from tactus.policy.dogwood_decision_point import DogwoodPolicyDecisionPoint

    tool_declarations = tool_declarations_from_agent_toolsets(agents.values())
    warn_about_loosely_typed_tool_inputs(tool_declarations)
    author_policy_decision_point = DogwoodPolicyDecisionPoint(
        policy_source,
        tool_declarations,
        principal_identifier=procedure_name,
        run_identifier=run_identifier,
        procedure_name=procedure_name,
        call_depth=call_depth,
        source_label=source_label,
        event_sink=event_sink,
        procedure_identifier_for_events=procedure_identifier_for_events,
    )
    for agent in agents.values():
        if hasattr(agent, "policy_decision_point"):
            agent.policy_decision_point = author_policy_decision_point
    return author_policy_decision_point
