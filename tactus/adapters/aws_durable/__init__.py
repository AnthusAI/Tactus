"""Optional adapter running Tactus procedures as AWS Lambda durable functions.

Requires the aws-durable extra. Nothing in core Tactus imports this package.
"""

import importlib.util as _importlib_util

if _importlib_util.find_spec("aws_durable_execution_sdk_python") is None:
    raise ImportError(
        "tactus.adapters.aws_durable requires the AWS durable execution SDK. "
        'Install it with: pip install "tactus[aws-durable]"'
    )

import importlib as _importlib
from typing import Any as _Any

_LAZY_EXPORTS = {
    "ApprovalDispatcher": ("tactus.adapters.aws_durable.approval_channel", "ApprovalDispatcher"),
    "ApprovalNotice": ("tactus.adapters.aws_durable.approval_channel", "ApprovalNotice"),
    "AWS_DURABLE_STEP_PAYLOAD_LIMIT_BYTES": (
        "tactus.adapters.aws_durable.errors",
        "AWS_DURABLE_STEP_PAYLOAD_LIMIT_BYTES",
    ),
    "DurableAdapterError": ("tactus.adapters.aws_durable.errors", "DurableAdapterError"),
    "DurableOperationNotSupportedError": (
        "tactus.adapters.aws_durable.errors",
        "DurableOperationNotSupportedError",
    ),
    "DurableProcedureFailedError": (
        "tactus.adapters.aws_durable.errors",
        "DurableProcedureFailedError",
    ),
    "DurableResultNotSerializableError": (
        "tactus.adapters.aws_durable.errors",
        "DurableResultNotSerializableError",
    ),
    "DurableStepPayloadTooLargeError": (
        "tactus.adapters.aws_durable.errors",
        "DurableStepPayloadTooLargeError",
    ),
    "DurableContextScope": ("tactus.adapters.aws_durable.execution_context", "DurableContextScope"),
    "DurableExecutionContext": (
        "tactus.adapters.aws_durable.execution_context",
        "DurableExecutionContext",
    ),
    "create_durable_handler": ("tactus.adapters.aws_durable.handler", "create_durable_handler"),
    "run_procedure_durably": ("tactus.adapters.aws_durable.handler", "run_procedure_durably"),
    "DynamoDbReactiveStore": (
        "tactus.adapters.aws_durable.reactive_dynamodb_store",
        "DynamoDbReactiveStore",
    ),
    "ForwardResult": ("tactus.adapters.aws_durable.reactive_forwarder", "ForwardResult"),
    "InboxForwarder": ("tactus.adapters.aws_durable.reactive_forwarder", "InboxForwarder"),
    "lambda_callback_completer": (
        "tactus.adapters.aws_durable.reactive_forwarder",
        "lambda_callback_completer",
    ),
    "create_reactive_durable_handler": (
        "tactus.adapters.aws_durable.reactive_handler",
        "create_reactive_durable_handler",
    ),
    "run_reactive_procedure_durably": (
        "tactus.adapters.aws_durable.reactive_handler",
        "run_reactive_procedure_durably",
    ),
    "DurableInbox": ("tactus.adapters.aws_durable.reactive_inbox", "DurableInbox"),
    "StoreBackedOutbox": ("tactus.adapters.aws_durable.reactive_inbox", "StoreBackedOutbox"),
    "CallableOutboundSink": (
        "tactus.adapters.aws_durable.reactive_outbound_sinks",
        "CallableOutboundSink",
    ),
    "DurableOutboundSink": (
        "tactus.adapters.aws_durable.reactive_outbound_sinks",
        "DurableOutboundSink",
    ),
    "SqsOutboundSink": ("tactus.adapters.aws_durable.reactive_outbound_sinks", "SqsOutboundSink"),
    "DurableInboxStore": ("tactus.adapters.aws_durable.reactive_store", "DurableInboxStore"),
    "DurableOutboxStore": ("tactus.adapters.aws_durable.reactive_store", "DurableOutboxStore"),
    "InMemoryReactiveStore": (
        "tactus.adapters.aws_durable.reactive_store",
        "InMemoryReactiveStore",
    ),
    "StoredInboxEvent": ("tactus.adapters.aws_durable.reactive_store", "StoredInboxEvent"),
    "WakeCallbackRecord": ("tactus.adapters.aws_durable.reactive_store", "WakeCallbackRecord"),
    "CheckpointRequest": ("tactus.adapters.aws_durable.operations", "CheckpointRequest"),
    "DurableOperationRegistry": (
        "tactus.adapters.aws_durable.operations",
        "DurableOperationRegistry",
    ),
    "build_default_operation_registry": (
        "tactus.adapters.aws_durable.operations",
        "build_default_operation_registry",
    ),
}


def __getattr__(exported_name: str) -> _Any:
    target = _LAZY_EXPORTS.get(exported_name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {exported_name!r}")
    module_name, attribute_name = target
    exported_value = getattr(_importlib.import_module(module_name), attribute_name)
    globals()[exported_name] = exported_value
    return exported_value


def __dir__() -> list:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))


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
