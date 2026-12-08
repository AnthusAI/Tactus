"""
Writes policy events in the trace format that Dogwood's own replay tools read.

Each line is one event: its timestamp, the principal and resource it is
scoped to, the request context for requests, and the logged record. Every
logged record also carries the caller pins Dogwood's lowering adds to each
event type, so the trace replays without Tactus.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal
from typing import Any, Mapping

from tactus.policy.vocabulary import REQUEST_EVENT_KIND

BARE_RECORD_KEY_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def cedar_literal(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Decimal):
        return f"decimal({json.dumps(str(value))})"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return f"decimal({json.dumps(str(Decimal(str(value))))})"
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, Mapping):
        if set(value) == {"__extn"}:
            extension = value["__extn"]
            return f"{extension['fn']}({json.dumps(extension['arg'])})"
        if set(value) == {"__entity"}:
            return cedar_entity_reference(value["__entity"])
        return (
            "{"
            + ", ".join(
                f"{record_key if BARE_RECORD_KEY_PATTERN.match(record_key) else json.dumps(record_key)}"
                f": {cedar_literal(record_value)}"
                for record_key, record_value in value.items()
            )
            + "}"
        )
    if isinstance(value, (list, tuple, set, frozenset)):
        return "[" + ", ".join(cedar_literal(element) for element in value) + "]"
    raise TypeError(f"Cannot write {type(value).__name__} as a Cedar value")


def cedar_entity_reference(entity: Mapping[str, Any]) -> str:
    return f"{entity['type']}::{json.dumps(str(entity['id']))}"


def dogwood_trace_line(dogwood_event: Mapping[str, Any]) -> str:
    action_namespace, _, action_name = str(dogwood_event["action"]).rpartition("::")
    principal_reference = cedar_entity_reference(dogwood_event["principal"])
    resource_reference = cedar_entity_reference(dogwood_event["resource"])
    line_parts = [
        f"@{dogwood_event['timestamp']}",
        f"scope(principal: {principal_reference}, resource: {resource_reference})",
    ]
    if dogwood_event["kind"] == REQUEST_EVENT_KIND:
        line_parts.append(
            "request_context("
            + ", ".join(
                f"{context_key}: {cedar_literal(context_value)}"
                for context_key, context_value in dogwood_event.get("context", {}).items()
            )
            + ")"
        )
    logged_fields = [
        f"{logged_key}: {cedar_literal(logged_value)}"
        for logged_key, logged_value in (dogwood_event.get("logged") or {}).items()
    ]
    logged_fields.append(f"callerPrincipal: {principal_reference}")
    logged_fields.append(f"callerResource: {resource_reference}")
    line_parts.append(
        f"{action_namespace}::{json.dumps(action_name)}::{dogwood_event['kind']}("
        + ", ".join(logged_fields)
        + ")"
    )
    return " ".join(line_parts)
