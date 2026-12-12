"""
Builds the decision point for a run, with one layer per policy present, and
hands it to every agent.

The action schema comes from the tools the agents can actually call, read from
their toolsets after setup, so policy names the same tools the model sees.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Optional

from tactus.policy.operator_policy_preparation import fit_operator_policy_to_procedure
from tactus.policy.vocabulary import (
    AUTHOR_POLICY_LAYER,
    MCP_TOOL_ACTION_GROUP,
    MODEL_CALL_ACTION,
    POLICY_NAMESPACE,
    OPERATOR_POLICY_LAYER,
    TOOL_ACTION_GROUP,
    mcp_server_action_group,
    POLICY_LAYERS_IN_REPORTING_ORDER,
    JsonTextPolicyFieldType,
    PolicyToolDeclaration,
    RecordPolicyFieldType,
)

logger = logging.getLogger(__name__)


async def tools_of_toolsets_listed_by_the_toolsets(agents: Iterable[Any]) -> dict[int, list]:
    tools_by_toolset_identity: dict[int, list] = {}
    for agent in agents:
        for toolset in getattr(agent, "toolsets", None) or []:
            if isinstance(getattr(toolset, "tools", None), Mapping):
                continue
            if not hasattr(toolset, "get_tools") or id(toolset) in tools_by_toolset_identity:
                continue
            from tactus.dspy.agent import _import_pydantic_ai_tooling

            try:
                RunContext, TestModel, RunUsage = _import_pydantic_ai_tooling()
                tools_by_name = await toolset.get_tools(
                    RunContext(deps=None, model=TestModel(), usage=RunUsage())
                )
            except Exception:
                logger.warning(
                    "[POLICY] Could not list the tools of toolset %r", toolset, exc_info=True
                )
                continue
            tools_by_toolset_identity[id(toolset)] = list(tools_by_name.values())
    return tools_by_toolset_identity


def pydantic_tools_of_toolset(
    toolset: Any, listed_tools_by_toolset_identity: Optional[Mapping[int, list]] = None
) -> list[Any]:
    toolset_tools = getattr(toolset, "tools", None)
    if isinstance(toolset_tools, Mapping):
        return list(toolset_tools.values())
    if listed_tools_by_toolset_identity and id(toolset) in listed_tools_by_toolset_identity:
        return list(listed_tools_by_toolset_identity[id(toolset)])
    if not hasattr(toolset, "get_tools"):
        return []
    from tactus.dspy.agent import _import_pydantic_ai_tooling, _run_coroutine_sync

    try:
        RunContext, TestModel, RunUsage = _import_pydantic_ai_tooling()
        tools_by_name = _run_coroutine_sync(
            toolset.get_tools(RunContext(deps=None, model=TestModel(), usage=RunUsage()))
        )
    except Exception:
        logger.warning("[POLICY] Could not list the tools of toolset %r", toolset, exc_info=True)
        return []
    return list(tools_by_name.values())


def input_json_schema_of_pydantic_tool(pydantic_tool: Any) -> Mapping[str, Any]:
    function_schema = getattr(pydantic_tool, "function_schema", None)
    input_json_schema = getattr(function_schema, "json_schema", None)
    if isinstance(input_json_schema, Mapping) and input_json_schema.get("properties"):
        return input_json_schema
    mcp_input_schema = getattr(pydantic_tool, "_mcp_input_schema", None)
    if isinstance(mcp_input_schema, Mapping) and mcp_input_schema.get("properties"):
        return mcp_input_schema
    tool_definition = getattr(pydantic_tool, "tool_def", None)
    parameters_json_schema = getattr(tool_definition, "parameters_json_schema", None)
    if isinstance(parameters_json_schema, Mapping):
        return parameters_json_schema
    if isinstance(input_json_schema, Mapping):
        return input_json_schema
    return {}


def name_of_pydantic_tool(pydantic_tool: Any) -> str:
    tool_name = getattr(pydantic_tool, "name", None)
    if tool_name:
        return tool_name
    return pydantic_tool.tool_def.name


def mcp_server_providing_tool(
    pydantic_tool: Any, action_name: str, mcp_server_names: Iterable[str]
) -> Optional[str]:
    looks_like_mcp_tool = hasattr(pydantic_tool, "tool_def") or hasattr(
        pydantic_tool, "_mcp_input_schema"
    )
    if not looks_like_mcp_tool:
        return None
    matching_server_names = [
        server_name for server_name in mcp_server_names if action_name.startswith(f"{server_name}_")
    ]
    if not matching_server_names:
        return None
    return max(matching_server_names, key=len)


@dataclass
class ToolsetsOfProcedureCode:
    toolsets: list


def tool_declarations_from_agent_toolsets(
    agents: Iterable[Any],
    mcp_server_names: Iterable[str] = (),
    listed_tools_by_toolset_identity: Optional[Mapping[int, list]] = None,
    additional_action_groups_by_tool_name: Optional[Mapping[str, Sequence[str]]] = None,
) -> list[PolicyToolDeclaration]:
    mcp_server_names = list(mcp_server_names)
    additional_action_groups_by_tool_name = additional_action_groups_by_tool_name or {}
    tool_declarations_by_name: dict[str, PolicyToolDeclaration] = {}
    for agent in agents:
        normalize_tool_name: Callable[[str], str] = getattr(
            agent, "_normalize_tool_name", lambda tool_name: tool_name
        )
        for toolset in getattr(agent, "toolsets", None) or []:
            for pydantic_tool in pydantic_tools_of_toolset(
                toolset, listed_tools_by_toolset_identity
            ):
                input_json_schema = input_json_schema_of_pydantic_tool(pydantic_tool)
                action_name = normalize_tool_name(name_of_pydantic_tool(pydantic_tool))
                mcp_server_name = mcp_server_providing_tool(
                    pydantic_tool, action_name, mcp_server_names
                )
                action_groups = (
                    (MCP_TOOL_ACTION_GROUP, mcp_server_action_group(mcp_server_name))
                    if mcp_server_name
                    else (TOOL_ACTION_GROUP,)
                ) + tuple(additional_action_groups_by_tool_name.get(action_name, ()))
                existing_declaration = tool_declarations_by_name.get(action_name)
                if existing_declaration is None:
                    tool_declarations_by_name[action_name] = PolicyToolDeclaration(
                        name=action_name,
                        input_json_schema=input_json_schema,
                        action_groups=action_groups,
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


_absent_tools_warnings_already_logged: set[str] = set()
# Hosts (Lambda, AgentCore) run many short runs in one process and turn this on, so the
# same warning is not repeated on every run; the CLI and the IDE show it every time.
log_absent_tools_warning_once_per_process = False


def operator_policy_fitted_to_actions(
    operator_policy_source: str, procedure_action_declarations: Sequence[PolicyToolDeclaration]
) -> Any:
    from tactus.policy.dogwood_decision_point import PolicyFittedToActions

    fitted_operator_policy = fit_operator_policy_to_procedure(
        operator_policy_source,
        [tool_declaration.name for tool_declaration in procedure_action_declarations],
    )
    absent_tools_warning = fitted_operator_policy.warning_about_absent_tools()
    if absent_tools_warning and not (
        log_absent_tools_warning_once_per_process
        and absent_tools_warning in _absent_tools_warnings_already_logged
    ):
        _absent_tools_warnings_already_logged.add(absent_tools_warning)
        logger.warning("[POLICY] %s", absent_tools_warning)
    return PolicyFittedToActions(
        policy_source=fitted_operator_policy.policy_source,
        additional_action_declarations=tuple(
            fitted_operator_policy.absent_tool_action_declarations
        ),
        rule_positions_as_written=fitted_operator_policy.kept_rule_positions,
    )


def build_layer_decision_point(
    policy_layer_source: PolicyLayerSource,
    tool_declarations: list[PolicyToolDeclaration],
    *,
    procedure_name: str,
    run_identifier: str,
    call_depth: int,
    principal_identifier: Optional[str] = None,
    layer_label: Optional[str] = None,
) -> Any:
    from tactus.policy.dogwood_decision_point import DogwoodPolicyDecisionPoint

    policy_source = policy_layer_source.policy_source
    additional_action_declarations: Sequence[PolicyToolDeclaration] = ()
    rule_positions_as_written = None
    refit_policy_to_actions = None
    if policy_layer_source.layer == OPERATOR_POLICY_LAYER:
        operator_policy_source = policy_layer_source.policy_source

        def refit_policy_to_actions(
            procedure_action_declarations: Sequence[PolicyToolDeclaration],
        ) -> Any:
            return operator_policy_fitted_to_actions(
                operator_policy_source, procedure_action_declarations
            )

        fitted_operator_policy = refit_policy_to_actions(tool_declarations)
        policy_source = fitted_operator_policy.policy_source
        additional_action_declarations = fitted_operator_policy.additional_action_declarations
        rule_positions_as_written = fitted_operator_policy.rule_positions_as_written
    return DogwoodPolicyDecisionPoint(
        policy_source,
        tool_declarations,
        principal_identifier=principal_identifier or procedure_name,
        run_identifier=run_identifier,
        procedure_name=procedure_name,
        call_depth=call_depth,
        layer=layer_label or policy_layer_source.layer,
        source_label=policy_layer_source.source_label,
        rule_positions_as_written=rule_positions_as_written,
        refit_policy_to_actions=refit_policy_to_actions,
        additional_action_declarations=additional_action_declarations,
    )


def agent_names_by_action(
    agents: Mapping[str, Any],
    mcp_server_names: Sequence[str],
    listed_tools_by_toolset_identity: Optional[Mapping[int, list]] = None,
) -> dict:
    agent_names_by_action_name: dict[str, list[str]] = {}
    for agent_key, agent in agents.items():
        agent_name = getattr(agent, "name", None) or agent_key
        agent_action_names = [MODEL_CALL_ACTION] + [
            tool_declaration.name
            for tool_declaration in tool_declarations_from_agent_toolsets(
                [agent], mcp_server_names, listed_tools_by_toolset_identity
            )
        ]
        for action_name in agent_action_names:
            agent_names_by_action_name.setdefault(action_name, []).append(agent_name)
    return agent_names_by_action_name


def unreachable_action_warnings(
    layer_decision_points: Sequence[tuple[str, Any]],
    agent_names_by_action_name: Mapping[str, Sequence[str]],
) -> list[str]:
    warnings = []
    for layer_label, decision_point in layer_decision_points:
        permit_rules = [rule for rule in decision_point.lowered_rules if rule.effect == "permit"]
        for action_name in sorted(agent_names_by_action_name):
            if not decision_point.governs_action("", action_name):
                continue
            action_groups = decision_point.action_groups_of(action_name)
            if any(
                permit_rule.scope_can_match_action(action_name, action_groups)
                for permit_rule in permit_rules
            ):
                continue
            layer_note = (
                "" if layer_label == AUTHOR_POLICY_LAYER else f" in the {layer_label} policy"
            )
            warnings.append(
                f'Policy warning: no permit{layer_note} matches {POLICY_NAMESPACE}::Action::"'
                f'{action_name}" (agents: {", ".join(agent_names_by_action_name[action_name])})'
            )
    return warnings


def history_restored_from(caller_layer_decision_points: Sequence[tuple[str, Any]]) -> list:
    for _, caller_layer_decision_point in caller_layer_decision_points:
        recorded_events = getattr(caller_layer_decision_point, "recorded_events", None)
        if recorded_events is not None:
            return [
                dataclasses.replace(
                    recorded_event, recorded_verdict=None, recorded_verdicts_by_layer={}
                )
                for recorded_event in recorded_events
            ]
    return []


def install_policy_layers_on_agents(
    *,
    policy_layer_sources: Sequence[PolicyLayerSource],
    agents: Mapping[str, Any],
    procedure_name: str,
    run_identifier: str,
    call_depth: int,
    event_sink: Optional[Callable[[Any], None]],
    procedure_identifier_for_events: Optional[str],
    mcp_server_names: Sequence[str] = (),
    caller_policy_decision_point: Optional[Any] = None,
    listed_tools_by_toolset_identity: Optional[Mapping[int, list]] = None,
    storage_backend: Optional[Any] = None,
    procedure_identifier_for_history: Optional[str] = None,
    run_identifier_for_history: Optional[str] = None,
    accept_changed_policy: bool = False,
    policy_changes_are_between_runs: bool = False,
    session_ran_before: bool = False,
    procedure_code_toolsets: Sequence[Any] = (),
    additional_action_groups_by_tool_name: Optional[Mapping[str, Sequence[str]]] = None,
    additional_action_declarations: Sequence[PolicyToolDeclaration] = (),
) -> Optional[Any]:
    tool_declarations = [
        *tool_declarations_from_agent_toolsets(
            [*agents.values(), ToolsetsOfProcedureCode(list(procedure_code_toolsets))],
            mcp_server_names,
            listed_tools_by_toolset_identity,
            additional_action_groups_by_tool_name,
        ),
        *additional_action_declarations,
    ]
    layered_decision_point = install_policy_layers_for_actions(
        policy_layer_sources=policy_layer_sources,
        tool_declarations=tool_declarations,
        agent_names_by_action_name=agent_names_by_action(
            agents, mcp_server_names, listed_tools_by_toolset_identity
        ),
        procedure_name=procedure_name,
        run_identifier=run_identifier,
        call_depth=call_depth,
        event_sink=event_sink,
        procedure_identifier_for_events=procedure_identifier_for_events,
        caller_policy_decision_point=caller_policy_decision_point,
        storage_backend=storage_backend,
        procedure_identifier_for_history=procedure_identifier_for_history,
        run_identifier_for_history=run_identifier_for_history,
        accept_changed_policy=accept_changed_policy,
        policy_changes_are_between_runs=policy_changes_are_between_runs,
        session_ran_before=session_ran_before,
    )
    if layered_decision_point is None:
        return None
    for agent in agents.values():
        if hasattr(agent, "policy_decision_point"):
            agent.policy_decision_point = layered_decision_point
    return layered_decision_point


def install_policy_layers_for_actions(
    *,
    policy_layer_sources: Sequence[PolicyLayerSource],
    tool_declarations: list[PolicyToolDeclaration],
    agent_names_by_action_name: Mapping[str, Sequence[str]],
    procedure_name: str,
    run_identifier: str,
    call_depth: int,
    event_sink: Optional[Callable[[Any], None]],
    procedure_identifier_for_events: Optional[str],
    caller_policy_decision_point: Optional[Any] = None,
    storage_backend: Optional[Any] = None,
    procedure_identifier_for_history: Optional[str] = None,
    run_identifier_for_history: Optional[str] = None,
    accept_changed_policy: bool = False,
    policy_changes_are_between_runs: bool = False,
    session_ran_before: bool = False,
) -> Optional[Any]:
    caller_layer_decision_points = (
        list(caller_policy_decision_point.layer_decision_points)
        if caller_policy_decision_point is not None
        else []
    )
    if caller_layer_decision_points:
        policy_layer_sources = [
            policy_layer_source
            for policy_layer_source in policy_layer_sources
            if policy_layer_source.layer != OPERATOR_POLICY_LAYER
        ]
    if not policy_layer_sources and not caller_layer_decision_points:
        return None
    from tactus.policy.layered_decision_point import LayeredPolicyDecisionPoint

    warn_about_loosely_typed_tool_inputs(tool_declarations)
    for _, caller_layer_decision_point in caller_layer_decision_points:
        caller_layer_decision_point.extend_with_actions(tool_declarations)
    policy_layer_sources_in_reporting_order = sorted(
        policy_layer_sources,
        key=lambda policy_layer_source: POLICY_LAYERS_IN_REPORTING_ORDER.index(
            policy_layer_source.layer
        ),
    )
    principal_identifier = (
        caller_policy_decision_point.principal_identifier
        if caller_policy_decision_point is not None
        else procedure_name
    )
    caller_action_declarations = [
        tool_declaration
        for _, caller_layer_decision_point in caller_layer_decision_points
        for tool_declaration in getattr(
            caller_layer_decision_point, "procedure_action_declarations", []
        )
    ]
    own_layer_decision_points = []
    for policy_layer_source in policy_layer_sources_in_reporting_order:
        own_layer_decision_point = build_layer_decision_point(
            policy_layer_source,
            tool_declarations,
            procedure_name=procedure_name,
            run_identifier=run_identifier,
            call_depth=call_depth,
            principal_identifier=principal_identifier,
            layer_label=(
                f"{policy_layer_source.layer} ({procedure_name})"
                if caller_layer_decision_points
                else None
            ),
        )
        if caller_layer_decision_points:
            own_layer_decision_point.extend_with_actions(caller_action_declarations)
            own_layer_decision_point.restore(history_restored_from(caller_layer_decision_points))
        own_layer_decision_points.append((own_layer_decision_point.layer, own_layer_decision_point))
    layer_decision_points = caller_layer_decision_points + own_layer_decision_points
    for policy_warning in unreachable_action_warnings(
        own_layer_decision_points, agent_names_by_action_name
    ):
        logger.warning("[POLICY] %s", policy_warning)
    from tactus.policy.durable_policy_history import (
        PolicyHistoryJournal,
        policy_fingerprint,
        restore_layered_history_from_journal,
    )

    if caller_policy_decision_point is not None:
        policy_history_journal = getattr(
            caller_policy_decision_point, "policy_history_journal", None
        )
    elif storage_backend is not None:
        policy_history_journal = PolicyHistoryJournal(
            storage_backend,
            procedure_identifier_for_history or procedure_name,
            run_identifier_for_history,
        )
    else:
        policy_history_journal = None
    layer_labels_by_policy_layer_source = {
        id(policy_layer_source): own_layer_decision_point.layer
        for policy_layer_source, (_, own_layer_decision_point) in zip(
            policy_layer_sources_in_reporting_order, own_layer_decision_points
        )
    }
    fingerprints_by_layer = {
        layer_labels_by_policy_layer_source[id(policy_layer_source)]: policy_fingerprint(
            policy_layer_source.policy_source
        )
        for policy_layer_source in policy_layer_sources_in_reporting_order
    }
    source_labels_by_layer = {
        layer_labels_by_policy_layer_source[id(policy_layer_source)]: (
            policy_layer_source.source_label
        )
        for policy_layer_source in policy_layer_sources_in_reporting_order
    }
    layered_decision_point = LayeredPolicyDecisionPoint(
        layer_decision_points,
        event_sink=event_sink,
        procedure_identifier_for_events=procedure_identifier_for_events,
        principal_identifier=principal_identifier,
        procedure_name_for_events=procedure_name if caller_layer_decision_points else None,
        call_depth_for_events=call_depth if caller_layer_decision_points else None,
        shared_decision_history=(
            caller_policy_decision_point.decision_history
            if caller_policy_decision_point is not None
            else None
        ),
        policy_history_journal=policy_history_journal,
    )
    if policy_history_journal is not None:
        if caller_policy_decision_point is None:
            restore_layered_history_from_journal(
                layered_decision_point,
                policy_history_journal,
                fingerprints_by_layer=fingerprints_by_layer,
                source_labels_by_layer=source_labels_by_layer,
                accept_changed_policy=accept_changed_policy,
                policy_changes_are_between_runs=policy_changes_are_between_runs,
                session_ran_before=session_ran_before,
            )
        else:
            policy_history_journal.check_and_record_fingerprints(
                fingerprints_by_layer,
                accept_changed_policy=accept_changed_policy,
                source_labels_by_layer=source_labels_by_layer,
                fingerprints_cover_every_top_level_layer=False,
            )
    return layered_decision_point
