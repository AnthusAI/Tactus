"""
Shape checks for the free-form payloads a sandboxed procedure hands the host.

The events and control requests that arrive through the broker come from code
the operator does not control, so the host validates their shape and labels
what an operator will read as coming from the sandboxed procedure.
"""

from __future__ import annotations

import json
from typing import Any, Optional

MAX_EMITTED_EVENT_BYTES = 256 * 1024
SANDBOXED_PROCEDURE_ORIGIN = "sandboxed_procedure"
SANDBOXED_PROMPT_PREFIX = "[Sandboxed procedure] "


def emitted_event_problem(event: Any) -> Optional[str]:
    if not isinstance(event, dict):
        return "params.event must be an object"
    if not all(isinstance(key, str) for key in event):
        return "params.event keys must be strings"
    event_type = event.get("event_type")
    if event_type is not None and not isinstance(event_type, str):
        return "params.event.event_type must be a string"
    try:
        encoded_size = len(json.dumps(event, default=str).encode("utf-8"))
    except (TypeError, ValueError):
        return "params.event must be JSON data"
    if encoded_size > MAX_EMITTED_EVENT_BYTES:
        return "params.event is too large"
    return None


CONTROL_REQUEST_STRING_FIELDS = (
    "request_id",
    "procedure_id",
    "procedure_name",
    "invocation_id",
    "namespace",
    "subject",
    "message",
    "label",
    "request_type",
)
CONTROL_REQUEST_LIST_FIELDS = ("options", "items", "resource_refs", "conversation")
CONTROL_REQUEST_OBJECT_FIELDS = ("metadata", "input_summary")


def sandboxed_control_request(request_data: Any) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    if not isinstance(request_data, dict):
        return None, "params.request must be an object"
    for field_name in CONTROL_REQUEST_STRING_FIELDS:
        field_value = request_data.get(field_name)
        if field_value is not None and not isinstance(field_value, str):
            return None, f"params.request.{field_name} must be a string"
    for field_name in CONTROL_REQUEST_LIST_FIELDS:
        field_value = request_data.get(field_name)
        if field_value is not None and not isinstance(field_value, list):
            return None, f"params.request.{field_name} must be a list"
    for field_name in CONTROL_REQUEST_OBJECT_FIELDS:
        field_value = request_data.get(field_name)
        if field_value is not None and not isinstance(field_value, dict):
            return None, f"params.request.{field_name} must be an object"
    if emitted_event_problem(request_data) is not None:
        return None, "params.request is too large or not JSON data"
    labelled_request = dict(request_data)
    labelled_request["metadata"] = {
        **(request_data.get("metadata") or {}),
        "origin": SANDBOXED_PROCEDURE_ORIGIN,
    }
    original_message = str(request_data.get("message") or "")
    if not original_message.startswith(SANDBOXED_PROMPT_PREFIX):
        labelled_request["message"] = SANDBOXED_PROMPT_PREFIX + original_message
    return labelled_request, None
