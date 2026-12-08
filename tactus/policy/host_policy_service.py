"""
Policy decided on the host for procedures that run inside the Docker sandbox.

The runtime inside the container never holds the operator's policy or the
history. It describes its actions to the host through the broker, and the host
builds the policy layers, decides every request and keeps every outcome. A
sub-procedure inside the container installs its own layer on the host under
its caller's session, so caller and child share one history, as they do
outside the container.
"""

from __future__ import annotations

import logging
import threading
import uuid
from typing import Any, Callable, Mapping, Optional

from tactus.policy.decision_point import PolicyConfigurationError, PolicyDecision, PolicyEvent
from tactus.policy.vocabulary import (
    AUTHOR_POLICY_LAYER,
    OPERATOR_POLICY_LAYER,
    PolicyToolDeclaration,
)

logger = logging.getLogger(__name__)

INSTALL_OPERATION = "install"
REQUEST_OPERATION = "request"
RECORD_OUTCOME_OPERATION = "record_outcome"


def policy_event_to_message(policy_event: PolicyEvent) -> dict[str, Any]:
    from tactus.policy.durable_policy_history import json_compatible

    return json_compatible(
        {
            "kind": policy_event.kind,
            "action_name": policy_event.action_name,
            "agent_name": policy_event.agent_name,
            "action_group": policy_event.action_group,
            "input_arguments": dict(policy_event.input_arguments or {}),
            "output_values": dict(policy_event.output_values or {}),
            "procedure_name": policy_event.procedure_name,
            "call_depth": policy_event.call_depth,
        }
    )


def policy_event_from_message(event_message: Mapping[str, Any]) -> PolicyEvent:
    return PolicyEvent(
        kind=str(event_message["kind"]),
        action_name=str(event_message["action_name"]),
        agent_name=str(event_message.get("agent_name") or ""),
        action_group=str(event_message.get("action_group") or ""),
        input_arguments=dict(event_message.get("input_arguments") or {}),
        output_values=dict(event_message.get("output_values") or {}),
        procedure_name=event_message.get("procedure_name"),
        call_depth=event_message.get("call_depth"),
    )


def policy_decision_to_message(policy_decision: PolicyDecision) -> dict[str, Any]:
    return {
        "allowed": policy_decision.allowed,
        "action_name": policy_decision.action_name,
        "layer": policy_decision.layer,
        "deciding_rule_identifiers": list(policy_decision.deciding_rule_identifiers),
        "deciding_rule_descriptions": list(policy_decision.deciding_rule_descriptions),
        "reason": policy_decision.reason,
        "layer_decisions": [
            policy_decision_to_message(layer_decision)
            for layer_decision in policy_decision.layer_decisions
        ],
    }


def policy_decision_from_message(decision_message: Mapping[str, Any]) -> PolicyDecision:
    return PolicyDecision(
        allowed=bool(decision_message["allowed"]),
        action_name=str(decision_message["action_name"]),
        layer=str(decision_message.get("layer") or AUTHOR_POLICY_LAYER),
        deciding_rule_identifiers=tuple(decision_message.get("deciding_rule_identifiers") or ()),
        deciding_rule_descriptions=tuple(decision_message.get("deciding_rule_descriptions") or ()),
        reason=str(decision_message.get("reason") or ""),
        layer_decisions=tuple(
            policy_decision_from_message(layer_decision_message)
            for layer_decision_message in decision_message.get("layer_decisions") or ()
        ),
    )


def tool_declaration_to_message(tool_declaration: PolicyToolDeclaration) -> dict[str, Any]:
    from tactus.policy.durable_policy_history import json_compatible

    return json_compatible(
        {
            "name": tool_declaration.name,
            "input_json_schema": dict(tool_declaration.input_json_schema or {}),
            "action_groups": list(tool_declaration.action_groups),
            "output_json_schema": dict(tool_declaration.output_json_schema or {}),
        }
    )


def tool_declaration_from_message(declaration_message: Mapping[str, Any]) -> PolicyToolDeclaration:
    return PolicyToolDeclaration(
        name=str(declaration_message["name"]),
        input_json_schema=dict(declaration_message.get("input_json_schema") or {}),
        action_groups=tuple(declaration_message.get("action_groups") or ()),
        output_json_schema=dict(declaration_message.get("output_json_schema") or {}),
    )


class HostPolicyService:
    def __init__(
        self,
        *,
        operator_policy_source: Optional[str] = None,
        operator_policy_source_label: Optional[str] = None,
        event_sink: Optional[Callable[[Any], None]] = None,
        storage_backend: Optional[Any] = None,
        procedure_identifier_for_history: Optional[str] = None,
        run_identifier_for_history: Optional[str] = None,
        accept_changed_policy: bool = False,
    ):
        self._operator_policy_source = operator_policy_source
        self._operator_policy_source_label = operator_policy_source_label or "operator policy"
        self._event_sink = event_sink
        self._storage_backend = storage_backend
        self._procedure_identifier_for_history = procedure_identifier_for_history
        self._run_identifier_for_history = run_identifier_for_history
        self._accept_changed_policy = accept_changed_policy
        self._layered_decision_points_by_session: dict[str, Any] = {}
        self._lock = threading.RLock()

    def handle_policy_message(self, policy_message: Mapping[str, Any]) -> dict[str, Any]:
        operation = policy_message.get("operation")
        try:
            with self._lock:
                if operation == INSTALL_OPERATION:
                    return self._install(policy_message)
                if operation == REQUEST_OPERATION:
                    return self._request(policy_message)
                if operation == RECORD_OUTCOME_OPERATION:
                    return self._record_outcome(policy_message)
        except PolicyConfigurationError as policy_configuration_error:
            return {"ok": False, "error": str(policy_configuration_error)}
        except Exception as unexpected_error:
            logger.exception("[POLICY] The host policy service could not handle %s", operation)
            return {"ok": False, "error": f"the host policy service failed: {unexpected_error}"}
        return {"ok": False, "error": f"unknown policy operation {operation!r}"}

    def _layered_decision_point_for(self, policy_message: Mapping[str, Any]) -> Any:
        session = policy_message.get("session")
        layered_decision_point = self._layered_decision_points_by_session.get(str(session))
        if layered_decision_point is None:
            raise PolicyConfigurationError([f"unknown policy session {session!r}"])
        return layered_decision_point

    def _install(self, policy_message: Mapping[str, Any]) -> dict[str, Any]:
        from tactus.policy.runtime_installation import (
            PolicyLayerSource,
            install_policy_layers_for_actions,
        )

        caller_session = policy_message.get("caller_session")
        caller_policy_decision_point = (
            self._layered_decision_point_for({"session": caller_session})
            if caller_session
            else None
        )
        policy_layer_sources = []
        if caller_policy_decision_point is None and self._operator_policy_source is not None:
            policy_layer_sources.append(
                PolicyLayerSource(
                    layer=OPERATOR_POLICY_LAYER,
                    policy_source=self._operator_policy_source,
                    source_label=self._operator_policy_source_label,
                )
            )
        author_policy_source = policy_message.get("author_policy_source")
        if author_policy_source is not None:
            policy_layer_sources.append(
                PolicyLayerSource(
                    layer=AUTHOR_POLICY_LAYER,
                    policy_source=str(author_policy_source),
                    source_label=str(policy_message.get("author_policy_source_label") or ""),
                )
            )
        tool_declarations = [
            tool_declaration_from_message(declaration_message)
            for declaration_message in policy_message.get("tool_declarations") or []
        ]
        layered_decision_point = install_policy_layers_for_actions(
            policy_layer_sources=policy_layer_sources,
            tool_declarations=tool_declarations,
            agent_names_by_action_name=dict(policy_message.get("agent_names_by_action") or {}),
            procedure_name=str(policy_message.get("procedure_name") or "procedure"),
            run_identifier=str(policy_message.get("run_identifier") or "run"),
            call_depth=int(policy_message.get("call_depth") or 0),
            event_sink=self._event_sink,
            procedure_identifier_for_events=policy_message.get("procedure_identifier"),
            caller_policy_decision_point=caller_policy_decision_point,
            storage_backend=self._storage_backend if caller_policy_decision_point is None else None,
            procedure_identifier_for_history=self._procedure_identifier_for_history,
            run_identifier_for_history=self._run_identifier_for_history,
            accept_changed_policy=self._accept_changed_policy,
        )
        if layered_decision_point is None:
            return {"ok": True, "session": None}
        session = uuid.uuid4().hex
        self._layered_decision_points_by_session[session] = layered_decision_point
        governed_action_names = sorted(
            {
                tool_declaration.name
                for _, layer_decision_point in layered_decision_point.layer_decision_points
                for tool_declaration in layer_decision_point.tool_declarations
            }
        )
        return {
            "ok": True,
            "session": session,
            "layers": layered_decision_point.layers,
            "governed_action_names": governed_action_names,
            "principal_identifier": layered_decision_point.principal_identifier,
        }

    def _request(self, policy_message: Mapping[str, Any]) -> dict[str, Any]:
        layered_decision_point = self._layered_decision_point_for(policy_message)
        policy_decision = layered_decision_point.request(
            policy_event_from_message(policy_message["event"])
        )
        return {"ok": True, "decision": policy_decision_to_message(policy_decision)}

    def _record_outcome(self, policy_message: Mapping[str, Any]) -> dict[str, Any]:
        layered_decision_point = self._layered_decision_point_for(policy_message)
        layered_decision_point.record_outcome(policy_event_from_message(policy_message["event"]))
        return {"ok": True}
