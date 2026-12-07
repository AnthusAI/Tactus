"""
The stable names that policies are written against.

Every privileged action a sandboxed procedure can take crosses the broker as one
of four action kinds. Each action names one resource, and carries context about
the run. The shape maps one to one onto Cedar's principal, action, resource and
context so that the built-in engine and the Cedar engine see the same request.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class PolicyActionKind(str, Enum):
    LLM_CHAT = "llm.chat"
    TOOL_CALL = "tool.call"
    MCP_CALL_TOOL = "mcp.call_tool"
    EGRESS_REQUEST = "egress.request"


VALID_POLICY_ACTION_NAMES: tuple[str, ...] = tuple(kind.value for kind in PolicyActionKind)


class PolicyResourceType(str, Enum):
    MODEL = "Model"
    TOOL = "Tool"
    MCP_TOOL = "McpTool"
    DESTINATION = "Destination"


RESOURCE_TYPE_FOR_ACTION_KIND: Mapping[PolicyActionKind, PolicyResourceType] = {
    PolicyActionKind.LLM_CHAT: PolicyResourceType.MODEL,
    PolicyActionKind.TOOL_CALL: PolicyResourceType.TOOL,
    PolicyActionKind.MCP_CALL_TOOL: PolicyResourceType.MCP_TOOL,
    PolicyActionKind.EGRESS_REQUEST: PolicyResourceType.DESTINATION,
}

RESOURCE_ATTRIBUTE_NAMES_FOR_ACTION_KIND: Mapping[PolicyActionKind, tuple[str, ...]] = {
    PolicyActionKind.LLM_CHAT: ("provider", "model"),
    PolicyActionKind.TOOL_CALL: ("tool",),
    PolicyActionKind.MCP_CALL_TOOL: ("server", "tool"),
    PolicyActionKind.EGRESS_REQUEST: ("destination", "host", "method", "path"),
}

PRINCIPAL_TYPE_NAME = "Procedure"
UNNAMED_PROCEDURE_IDENTIFIER = "unnamed"


def parse_policy_action_kind(action_name: str) -> PolicyActionKind:
    try:
        return PolicyActionKind(action_name)
    except ValueError as unknown_action_error:
        raise ValueError(
            f"Unknown policy action {action_name!r}. "
            f"Valid actions: {', '.join(VALID_POLICY_ACTION_NAMES)}"
        ) from unknown_action_error


@dataclass(frozen=True)
class PolicyResource:
    resource_type: PolicyResourceType
    attributes: Mapping[str, str]

    @property
    def identifier(self) -> str:
        if self.resource_type is PolicyResourceType.MODEL:
            return self.attributes.get("model", "")
        if self.resource_type is PolicyResourceType.TOOL:
            return self.attributes.get("tool", "")
        if self.resource_type is PolicyResourceType.MCP_TOOL:
            return f"{self.attributes.get('server', '')}/{self.attributes.get('tool', '')}"
        method_and_path = (
            f"{self.attributes.get('method', '')} {self.attributes.get('path', '')}".strip()
        )
        destination_name = self.attributes.get("destination") or self.attributes.get("host", "")
        return f"{destination_name} {method_and_path}".strip()

    def to_event_payload(self) -> dict[str, Any]:
        return {
            "type": self.resource_type.value,
            "id": self.identifier,
            "attributes": dict(self.attributes),
        }


@dataclass(frozen=True)
class PolicyRequest:
    action_kind: PolicyActionKind
    resource: PolicyResource
    procedure_identifier: str = UNNAMED_PROCEDURE_IDENTIFIER
    run_identifier: str = ""
    argument_names: tuple[str, ...] = ()
    arguments: Mapping[str, Any] = field(default_factory=dict)
    history_context: Mapping[str, Any] = field(default_factory=dict)

    def with_history_context(self, history_context: Mapping[str, Any]) -> PolicyRequest:
        return dataclasses.replace(self, history_context=dict(history_context))


def build_llm_chat_policy_request(
    *, provider_name: str, model_name: str, **request_context: Any
) -> PolicyRequest:
    return PolicyRequest(
        action_kind=PolicyActionKind.LLM_CHAT,
        resource=PolicyResource(
            PolicyResourceType.MODEL, {"provider": provider_name, "model": model_name}
        ),
        **request_context,
    )


def build_tool_call_policy_request(
    *, tool_name: str, tool_arguments: Mapping[str, Any] | None = None, **request_context: Any
) -> PolicyRequest:
    tool_arguments = dict(tool_arguments or {})
    return PolicyRequest(
        action_kind=PolicyActionKind.TOOL_CALL,
        resource=PolicyResource(PolicyResourceType.TOOL, {"tool": tool_name}),
        argument_names=tuple(sorted(tool_arguments)),
        arguments=tool_arguments,
        **request_context,
    )


def build_mcp_call_tool_policy_request(
    *,
    server_name: str,
    tool_name: str,
    tool_arguments: Mapping[str, Any] | None = None,
    **request_context: Any,
) -> PolicyRequest:
    tool_arguments = dict(tool_arguments or {})
    return PolicyRequest(
        action_kind=PolicyActionKind.MCP_CALL_TOOL,
        resource=PolicyResource(
            PolicyResourceType.MCP_TOOL, {"server": server_name, "tool": tool_name}
        ),
        argument_names=tuple(sorted(tool_arguments)),
        arguments=tool_arguments,
        **request_context,
    )


def build_egress_request_policy_request(
    *,
    destination_name: str,
    host: str,
    method: str,
    path: str,
    **request_context: Any,
) -> PolicyRequest:
    return PolicyRequest(
        action_kind=PolicyActionKind.EGRESS_REQUEST,
        resource=PolicyResource(
            PolicyResourceType.DESTINATION,
            {
                "destination": destination_name,
                "host": host,
                "method": method.upper(),
                "path": path,
            },
        ),
        **request_context,
    )
