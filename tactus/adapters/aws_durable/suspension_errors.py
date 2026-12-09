"""Errors raised by the durable callback, wait and child mappings."""

from tactus.adapters.aws_durable.errors import DurableAdapterError


class DurableCallbackResponseInvalidError(DurableAdapterError):
    """A callback payload does not satisfy the interaction's response_schema."""

    def __init__(self, step_name: str, validation_message: str):
        self.step_name = step_name
        super().__init__(
            f"Durable callback '{step_name}' completed with a payload that does not match the "
            f"declared response_schema: {validation_message}"
        )


class DurableCallbackPayloadMalformedError(DurableAdapterError):
    """A callback payload is not valid JSON."""

    def __init__(self, step_name: str, payload_description: str):
        self.step_name = step_name
        super().__init__(
            f"Durable callback '{step_name}' completed with a payload that is not valid JSON: "
            f"{payload_description}"
        )


class DurableInteractionCaptureError(DurableAdapterError):
    """A human interaction checkpoint did not issue a wait_for_human request."""

    def __init__(self, step_name: str, checkpoint_type: str):
        self.step_name = step_name
        self.checkpoint_type = checkpoint_type
        super().__init__(
            f"Durable step '{step_name}' (checkpoint type '{checkpoint_type}') did not request "
            "a human interaction, so no callback could be created for it."
        )


class ScheduledContinuationConflictError(DurableAdapterError):
    """A replayed Procedure.defer differs from the continuation recorded for its position."""

    def __init__(self, step_name: str, recorded_request: dict, supplied_request: dict):
        self.step_name = step_name
        self.recorded_request = recorded_request
        self.supplied_request = supplied_request
        super().__init__(
            f"Scheduled continuation conflict at durable step '{step_name}': the durable "
            f"checkpoint recorded {recorded_request}, but replay supplied {supplied_request}. "
            "Execution fails closed instead of waiting for a different continuation."
        )


class ExternalChildWaitConflictError(DurableAdapterError):
    """A replayed Procedure.await_children differs from the wait recorded for its position."""

    def __init__(self, step_name: str, recorded_request: dict, supplied_request: dict):
        self.step_name = step_name
        self.recorded_request = recorded_request
        self.supplied_request = supplied_request
        super().__init__(
            f"External child wait conflict at durable step '{step_name}': the durable "
            f"checkpoint recorded {recorded_request}, but replay supplied {supplied_request}. "
            "Execution fails closed instead of awaiting different children."
        )
