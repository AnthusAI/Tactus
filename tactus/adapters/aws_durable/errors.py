"""Error types raised by the AWS durable execution adapter."""

from aws_durable_execution_sdk_python.exceptions import ExecutionError

AWS_DURABLE_STEP_PAYLOAD_LIMIT_BYTES = 1_048_576


class DurableAdapterError(ExecutionError):
    """Base for adapter failures, which fail the durable execution without retry."""


class DurableStepPayloadTooLargeError(DurableAdapterError):
    """A checkpointed result would exceed the AWS durable step payload limit."""

    def __init__(
        self,
        step_name: str,
        checkpoint_type: str,
        payload_bytes: int,
        limit_bytes: int,
        source_description: str,
    ):
        self.step_name = step_name
        self.checkpoint_type = checkpoint_type
        self.payload_bytes = payload_bytes
        self.limit_bytes = limit_bytes
        super().__init__(
            f"Durable step '{step_name}' (checkpoint type '{checkpoint_type}', "
            f"{source_description}) produced a {payload_bytes:,}-byte result, which exceeds "
            f"the {limit_bytes:,}-byte limit AWS places on one saved step result. "
            "Return a summary, an identifier, or a reference to stored data instead of the "
            "full result, and keep long transcripts out of procedure state between steps."
        )


class DurableResultNotSerializableError(DurableAdapterError):
    """A checkpointed result cannot be represented as JSON for a saved step."""

    def __init__(self, step_name: str, checkpoint_type: str, value_type: str):
        self.step_name = step_name
        self.checkpoint_type = checkpoint_type
        self.value_type = value_type
        super().__init__(
            f"Durable step '{step_name}' (checkpoint type '{checkpoint_type}') returned a value "
            f"of type '{value_type}' that cannot be saved as JSON. Return plain tables, "
            "strings, numbers, and booleans from checkpointed steps."
        )


class DurableOperationNotSupportedError(DurableAdapterError):
    """A checkpoint type has no durable operation registered for it yet."""

    def __init__(self, step_name: str, checkpoint_type: str):
        self.step_name = step_name
        self.checkpoint_type = checkpoint_type
        super().__init__(
            f"Durable step '{step_name}' uses checkpoint type '{checkpoint_type}', which has no "
            "durable operation registered in this adapter yet. Register a strategy for it in "
            "the DurableOperationRegistry."
        )


class DurableProcedureFailedError(DurableAdapterError):
    """The procedure finished without success, so the durable execution fails."""
