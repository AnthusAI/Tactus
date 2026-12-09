"""Optional adapter running Tactus procedures as AWS Lambda durable functions.

Requires the aws-durable extra. Nothing in core Tactus imports this package.
"""

try:
    import aws_durable_execution_sdk_python  # noqa: F401
except ImportError as import_error:
    raise ImportError(
        "tactus.adapters.aws_durable requires the AWS durable execution SDK. "
        'Install it with: pip install "tactus[aws-durable]"'
    ) from import_error

from tactus.adapters.aws_durable.approval_channel import (
    ApprovalDispatcher,
    ApprovalNotice,
)
from tactus.adapters.aws_durable.errors import (
    AWS_DURABLE_STEP_PAYLOAD_LIMIT_BYTES,
    DurableAdapterError,
    DurableOperationNotSupportedError,
    DurableProcedureFailedError,
    DurableResultNotSerializableError,
    DurableStepPayloadTooLargeError,
)
from tactus.adapters.aws_durable.execution_context import (
    DurableContextScope,
    DurableExecutionContext,
)
from tactus.adapters.aws_durable.handler import create_durable_handler, run_procedure_durably
from tactus.adapters.aws_durable.operations import (
    CheckpointRequest,
    DurableOperationRegistry,
    build_default_operation_registry,
)

__all__ = [
    "ApprovalDispatcher",
    "ApprovalNotice",
    "AWS_DURABLE_STEP_PAYLOAD_LIMIT_BYTES",
    "CheckpointRequest",
    "DurableAdapterError",
    "DurableContextScope",
    "DurableExecutionContext",
    "DurableOperationNotSupportedError",
    "DurableOperationRegistry",
    "DurableProcedureFailedError",
    "DurableResultNotSerializableError",
    "DurableStepPayloadTooLargeError",
    "build_default_operation_registry",
    "create_durable_handler",
    "run_procedure_durably",
]
