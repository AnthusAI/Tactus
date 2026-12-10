"""Human.* interactions as durable callbacks.

The callback is its own durable operation on the DurableContext, never nested in a step:
the SDK's wait_for_callback and step are peer operations.
"""

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

import jsonschema
from aws_durable_execution_sdk_python.config import Duration, WaitForCallbackConfig
from aws_durable_execution_sdk_python.exceptions import CallbackTimeoutError

from tactus.adapters.aws_durable.approval_channel import ApprovalDispatcher, ApprovalNotice
from tactus.adapters.aws_durable.operations import CheckpointRequest
from tactus.adapters.aws_durable.suspension_errors import (
    DurableCallbackPayloadMalformedError,
    DurableCallbackResponseInvalidError,
    DurableInteractionCaptureError,
)
from tactus.protocols.models import HITLResponse

logger = logging.getLogger(__name__)

APPROVAL_REQUEST_TYPE = "approval"
RESPONSE_VALUE_KEY = "value"
APPROVAL_RESPONSE_KEY = "approved"
RESPONDED_AT_KEY = "responded_at"


class CapturedHumanInteraction(Exception):
    """Carries the arguments of a wait_for_human call out of the checkpoint function."""

    def __init__(self, interaction: Dict[str, Any]):
        self.interaction = interaction
        super().__init__("human interaction captured")


def capture_human_interaction(execution_context: Any, request: CheckpointRequest) -> Dict[str, Any]:
    """Run the checkpoint function only far enough to learn what it asks the human."""

    def capture(
        request_type: str,
        message: str,
        timeout_seconds: Optional[int],
        default_value: Any,
        options: Optional[list],
        metadata: dict,
    ) -> Any:
        raise CapturedHumanInteraction(
            {
                "request_type": request_type,
                "message": message,
                "timeout_seconds": timeout_seconds,
                "default_value": default_value,
                "options": options,
                "metadata": dict(metadata or {}),
            }
        )

    execution_context.wait_for_human = capture
    try:
        request.function_to_run()
    except CapturedHumanInteraction as captured:
        return captured.interaction
    finally:
        del execution_context.wait_for_human
    raise DurableInteractionCaptureError(request.step_name, request.checkpoint_type)


def decode_callback_payload(raw_payload: Any, step_name: str) -> Any:
    if raw_payload is None:
        return None
    if isinstance(raw_payload, (bytes, bytearray)):
        raw_payload = bytes(raw_payload).decode("utf-8")
    if not isinstance(raw_payload, str):
        return raw_payload
    if not raw_payload.strip():
        return None
    try:
        return json.loads(raw_payload)
    except json.JSONDecodeError as decode_error:
        raise DurableCallbackPayloadMalformedError(step_name, str(decode_error)) from decode_error


def response_value_from_payload(request_type: str, payload: Any) -> Any:
    """The callback payload is the answer itself, or an object that wraps it.

    An object with a "value" key supplies the answer in that key, and an approval may also
    be completed with {"approved": true}. Any other payload is the answer as sent.
    """
    if isinstance(payload, dict):
        if RESPONSE_VALUE_KEY in payload:
            return payload[RESPONSE_VALUE_KEY]
        if request_type == APPROVAL_REQUEST_TYPE and APPROVAL_RESPONSE_KEY in payload:
            return payload[APPROVAL_RESPONSE_KEY]
    return payload


def responded_at_from_payload(payload: Any) -> datetime:
    if isinstance(payload, dict) and isinstance(payload.get(RESPONDED_AT_KEY), str):
        try:
            parsed = datetime.fromisoformat(payload[RESPONDED_AT_KEY].replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                return parsed.astimezone(timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def validate_against_response_schema(value: Any, response_schema: Any, step_name: str) -> None:
    if response_schema is None:
        return
    try:
        jsonschema.validate(instance=value, schema=response_schema)
    except jsonschema.ValidationError as validation_error:
        location = ".".join(str(part) for part in validation_error.absolute_path)
        suffix = f" at {location}" if location else ""
        raise DurableCallbackResponseInvalidError(
            step_name, f"{validation_error.message}{suffix}"
        ) from validation_error
    except jsonschema.SchemaError as schema_error:
        raise DurableCallbackResponseInvalidError(
            step_name, f"response_schema is invalid: {schema_error.message}"
        ) from schema_error


def build_approval_notice(
    execution_context: Any,
    request: CheckpointRequest,
    interaction: Dict[str, Any],
    callback_id: str,
) -> ApprovalNotice:
    metadata = interaction["metadata"]
    timeout_seconds = interaction["timeout_seconds"]
    expires_at = metadata.get("expires_at")
    if expires_at is None and timeout_seconds:
        expiry = datetime.now(timezone.utc) + timedelta(seconds=timeout_seconds)
        expires_at = expiry.isoformat().replace("+00:00", "Z")
    return ApprovalNotice(
        callback_id=callback_id,
        procedure_id=execution_context.procedure_id,
        step_name=request.step_name,
        request_type=interaction["request_type"],
        message=interaction["message"],
        action_key=metadata.get("action_key"),
        options=interaction["options"],
        response_schema=metadata.get("response_schema"),
        ui_schema=metadata.get("ui_schema"),
        resource_refs=metadata.get("resource_refs"),
        preconditions=metadata.get("preconditions"),
        expires_at=expires_at,
        timeout_seconds=timeout_seconds,
        default_value=interaction["default_value"],
        metadata=metadata,
        execution_arn=durable_execution_arn(execution_context),
    )


def durable_execution_arn(execution_context: Any) -> Optional[str]:
    """The ARN of the durable execution waiting on the callback, when the SDK exposes it."""
    durable_context = getattr(execution_context, "durable_context", None)
    for holder in (durable_context, getattr(durable_context, "state", None)):
        arn = getattr(holder, "durable_execution_arn", None)
        if isinstance(arn, str) and arn:
            return arn
    return None


class HumanCallbackStrategy:
    """Durable strategy for hitl_* checkpoints: one wait_for_callback per interaction."""

    def __init__(self, approval_dispatcher: Optional[ApprovalDispatcher] = None):
        self.approval_dispatcher = approval_dispatcher or ApprovalDispatcher()

    def __call__(self, execution_context: Any, request: CheckpointRequest) -> HITLResponse:
        interaction = capture_human_interaction(execution_context, request)
        timeout_seconds = interaction["timeout_seconds"]
        callback_config = WaitForCallbackConfig(
            timeout=Duration.from_seconds(timeout_seconds if timeout_seconds else 0)
        )

        def submit_to_approval_channel(callback_id: str, submitter_context: Any) -> None:
            self.approval_dispatcher.dispatch(
                build_approval_notice(execution_context, request, interaction, callback_id)
            )

        try:
            raw_payload = execution_context.durable_context.wait_for_callback(
                submit_to_approval_channel, name=request.step_name, config=callback_config
            )
        except CallbackTimeoutError:
            logger.info(
                "Durable callback '%s' timed out; using the default value", request.step_name
            )
            return HITLResponse(
                value=interaction["default_value"],
                responded_at=datetime.now(timezone.utc),
                timed_out=True,
            )

        payload = decode_callback_payload(raw_payload, request.step_name)
        response_value = response_value_from_payload(interaction["request_type"], payload)
        validate_against_response_schema(
            response_value, interaction["metadata"].get("response_schema"), request.step_name
        )
        return HITLResponse(
            value=response_value,
            responded_at=responded_at_from_payload(payload),
            timed_out=False,
        )
