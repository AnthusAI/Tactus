"""
Builds the decision point for a run, with one layer per policy present, and
hands it to every agent.

The action schema comes from the tools the agents can actually call, read from
their toolsets after setup, so policy names the same tools the model sees.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Optional

from tactus.policy.operator_policy_preparation import fit_operator_policy_to_procedure
from tactus.policy.vocabulary import (
    OPERATOR_POLICY_LAYER,
    POLICY_LAYERS_IN_REPORTING_ORDER,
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


@dataclass(frozen=True)
class PolicyLayerSource:
    layer: str
    policy_source: str
    source_label: str


def build_layer_decision_point(
    policy_layer_source: PolicyLayerSource,
    tool_declarations: list[PolicyToolDeclaration],
    *,
    procedure_name: str,
    run_identifier: str,
    call_depth: int,
) -> Any:
    from tactus.policy.dogwood_decision_point import DogwoodPolicyDecisionPoint

    policy_source = policy_layer_source.policy_source
    declarations_for_this_layer = list(tool_declarations)
    rule_positions_as_written = None
    if policy_layer_source.layer == OPERATOR_POLICY_LAYER:
        fitted_operator_policy = fit_operator_policy_to_procedure(
            policy_source,
            [tool_declaration.name for tool_declaration in tool_declarations],
        )
        absent_tools_warning = fitted_operator_policy.warning_about_absent_tools()
        if absent_tools_warning:
            logger.warning("[POLICY] %s", absent_tools_warning)
        policy_source = fitted_operator_policy.policy_source
        declarations_for_this_layer.extend(fitted_operator_policy.absent_tool_action_declarations)
        rule_positions_as_written = fitted_operator_policy.kept_rule_positions
    return DogwoodPolicyDecisionPoint(
        policy_source,
        declarations_for_this_layer,
        principal_identifier=procedure_name,
        run_identifier=run_identifier,
        procedure_name=procedure_name,
        call_depth=call_depth,
        layer=policy_layer_source.layer,
        source_label=policy_layer_source.source_label,
        rule_positions_as_written=rule_positions_as_written,
    )


def install_policy_layers_on_agents(
    *,
    policy_layer_sources: Sequence[PolicyLayerSource],
    agents: Mapping[str, Any],
    procedure_name: str,
    run_identifier: str,
    call_depth: int,
    event_sink: Optional[Callable[[Any], None]],
    procedure_identifier_for_events: Optional[str],
) -> Optional[Any]:
    if not policy_layer_sources:
        return None
    from tactus.policy.layered_decision_point import LayeredPolicyDecisionPoint

    tool_declarations = tool_declarations_from_agent_toolsets(agents.values())
    warn_about_loosely_typed_tool_inputs(tool_declarations)
    policy_layer_sources_in_reporting_order = sorted(
        policy_layer_sources,
        key=lambda policy_layer_source: POLICY_LAYERS_IN_REPORTING_ORDER.index(
            policy_layer_source.layer
        ),
    )
    layered_decision_point = LayeredPolicyDecisionPoint(
        [
            (
                policy_layer_source.layer,
                build_layer_decision_point(
                    policy_layer_source,
                    tool_declarations,
                    procedure_name=procedure_name,
                    run_identifier=run_identifier,
                    call_depth=call_depth,
                ),
            )
            for policy_layer_source in policy_layer_sources_in_reporting_order
        ],
        event_sink=event_sink,
        procedure_identifier_for_events=procedure_identifier_for_events,
    )
    for agent in agents.values():
        if hasattr(agent, "policy_decision_point"):
            agent.policy_decision_point = layered_decision_point
    return layered_decision_point
