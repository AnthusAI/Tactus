"""
Translation between broker wire requests and policy requests.

Each broker method that performs a privileged action maps to one policy action.
Requests whose parameters are malformed map to nothing, so the method's own
handler rejects them with its usual error before policy is consulted.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Optional

from tactus.policy.builtin_allow_list_engine import HOST_TOOL_ALLOW_LIST_RULE_IDENTIFIER
from tactus.policy.engine import PolicyDeniedError
from tactus.policy.vocabulary import (
    PolicyRequest,
    build_llm_chat_policy_request,
    build_mcp_call_tool_policy_request,
    build_tool_call_policy_request,
)

LEGACY_HOST_TOOL_DENIAL_ERROR_TYPE = "ToolNotAllowed"


def _non_empty_string(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and value else None


def policy_request_for_broker_method(
    broker_method: str, broker_params: Mapping[str, Any]
) -> Optional[PolicyRequest]:
    if broker_method == "llm.chat":
        model_name = _non_empty_string(broker_params.get("model"))
        if model_name is None:
            return None
        return build_llm_chat_policy_request(
            provider_name=broker_params.get("provider") or "openai", model_name=model_name
        )
    if broker_method in ("tool.call", "mcp.call_tool"):
        tool_name = _non_empty_string(broker_params.get("name"))
        tool_arguments = broker_params.get("args") or {}
        if tool_name is None or not isinstance(tool_arguments, Mapping):
            return None
        if broker_method == "tool.call":
            return build_tool_call_policy_request(
                tool_name=tool_name, tool_arguments=tool_arguments
            )
        server_name = _non_empty_string(broker_params.get("server"))
        if server_name is None:
            return None
        return build_mcp_call_tool_policy_request(
            server_name=server_name, tool_name=tool_name, tool_arguments=tool_arguments
        )
    return None


def broker_error_event_for_policy_denial(
    broker_request_identifier: str, policy_denied_error: PolicyDeniedError
) -> dict[str, Any]:
    error_payload = policy_denied_error.to_error_payload()
    if policy_denied_error.policy_decision.rule_identifier == HOST_TOOL_ALLOW_LIST_RULE_IDENTIFIER:
        error_payload["type"] = LEGACY_HOST_TOOL_DENIAL_ERROR_TYPE
        error_payload["message"] = (
            f"Tool not allowlisted: {policy_denied_error.policy_request.resource.identifier}"
        )
    return {"id": broker_request_identifier, "event": "error", "error": error_payload}
