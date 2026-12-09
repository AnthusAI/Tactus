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
from tactus.adapters.aws_durable.reactive_dynamodb_store import DynamoDbReactiveStore
from tactus.adapters.aws_durable.reactive_forwarder import (
    ForwardResult,
    InboxForwarder,
    lambda_callback_completer,
)
from tactus.adapters.aws_durable.reactive_handler import (
    create_reactive_durable_handler,
    run_reactive_procedure_durably,
)
from tactus.adapters.aws_durable.reactive_inbox import DurableInbox, StoreBackedOutbox
from tactus.adapters.aws_durable.reactive_outbound_sinks import (
    CallableOutboundSink,
    DurableOutboundSink,
    SqsOutboundSink,
)
from tactus.adapters.aws_durable.reactive_store import (
    DurableInboxStore,
    DurableOutboxStore,
    InMemoryReactiveStore,
    StoredInboxEvent,
    WakeCallbackRecord,
)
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
    "CallableOutboundSink",
    "DurableInbox",
    "DurableInboxStore",
    "DurableOutboundSink",
    "DurableOutboxStore",
    "DynamoDbReactiveStore",
    "ForwardResult",
    "InMemoryReactiveStore",
    "InboxForwarder",
    "SqsOutboundSink",
    "StoreBackedOutbox",
    "StoredInboxEvent",
    "WakeCallbackRecord",
    "build_default_operation_registry",
    "create_durable_handler",
    "create_reactive_durable_handler",
    "lambda_callback_completer",
    "run_procedure_durably",
    "run_reactive_procedure_durably",
]
