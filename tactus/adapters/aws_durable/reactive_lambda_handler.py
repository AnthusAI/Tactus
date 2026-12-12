"""Ready-made entry point for deploying a reactive Tactus procedure as a Lambda durable function.

Point the function handler at tactus.adapters.aws_durable.reactive_lambda_handler.handler and
set these environment variables:

  TACTUS_PROCEDURE_PATH              the reactive .tac file packaged with the function (a relative
                                     path resolves against LAMBDA_TASK_ROOT, then the working
                                     directory)
  TACTUS_REACTIVE_TABLE_NAME         the DynamoDB table of the inbox store
  TACTUS_REACTIVE_INBOX_ID           the partition key value that names this inbox (default: the
                                     procedure file name without its extension)
  TACTUS_REACTIVE_OUTBOUND_QUEUE_URL the SQS queue policy-approved outbox messages go to
  TACTUS_REACTIVE_OUTBOUND_QUEUE_FIFO "true" if that queue is FIFO (default "false")
  TACTUS_APPROVAL_HANDLER            optional "package.module:callable" for approval notices, as
                                     for the one-shot entry point
  TACTUS_OPERATOR_POLICY_PATH        optional Dogwood operator policy file packaged with the
                                     function
  TACTUS_REACTIVE_POLICY_HISTORY_ACROSS_EXECUTIONS
                                     "false" to start each execution's policy history empty
                                     (default "true": a new execution on the inbox counts what
                                     earlier ones did, so a restart does not reset daily limits)

The invocation event is ignored. One execution runs for the life of the inbox: it suspends when
idle, and ends when the store records a stop request.
"""

import os
from typing import Any, Callable, Mapping, Optional

from tactus.adapters.tenant_scope import (
    TENANT_SCOPE_ENVIRONMENT_VARIABLE,
    tenant_scope_is_required,
)
from tactus.adapters.model_key_secret import load_model_key_from_secret_when_configured
from tactus.adapters.aws_durable.approval_channel import ApprovalDispatcher
from tactus.adapters.aws_durable.lambda_handler import (
    APPROVAL_HANDLER_ENVIRONMENT_VARIABLE,
    LambdaHandlerConfigurationError,
    resolve_approval_handler,
    resolve_procedure_path,
)
from tactus.adapters.aws_durable.reactive_dynamodb_store import DynamoDbReactiveStore
from tactus.adapters.aws_durable.reactive_outbound_sinks import SqsOutboundSink

TABLE_NAME_ENVIRONMENT_VARIABLE = "TACTUS_REACTIVE_TABLE_NAME"
INBOX_ID_ENVIRONMENT_VARIABLE = "TACTUS_REACTIVE_INBOX_ID"
OUTBOUND_QUEUE_URL_ENVIRONMENT_VARIABLE = "TACTUS_REACTIVE_OUTBOUND_QUEUE_URL"
OUTBOUND_QUEUE_FIFO_ENVIRONMENT_VARIABLE = "TACTUS_REACTIVE_OUTBOUND_QUEUE_FIFO"
POLICY_HISTORY_ACROSS_EXECUTIONS_ENVIRONMENT_VARIABLE = (
    "TACTUS_REACTIVE_POLICY_HISTORY_ACROSS_EXECUTIONS"
)


def required_environment_value(environment: Mapping[str, str], variable_name: str) -> str:
    value = environment.get(variable_name)
    if not value:
        raise LambdaHandlerConfigurationError(f"Set {variable_name} for the reactive handler.")
    return value


def build_reactive_handler_from_environment(
    environment: Optional[Mapping[str, str]] = None,
    table: Any = None,
    sqs_client: Any = None,
    approval_handlers: Optional[list] = None,
    **run_options: Any,
) -> Callable[[Any, Any], Any]:
    """Build the durable handler from environment variables.

    `table` and `sqs_client` replace the boto3 objects the handler would otherwise create,
    which keeps tests off the network and keeps boto3 out of every other import.
    """
    from tactus.adapters.aws_durable.operations import build_default_operation_registry
    from tactus.adapters.aws_durable.reactive_handler import create_reactive_durable_handler

    from tactus.policy.host_logging import send_policy_decisions_to_the_host_log

    send_policy_decisions_to_the_host_log()
    environment = os.environ if environment is None else environment
    load_model_key_from_secret_when_configured(environment)
    procedure_path = resolve_procedure_path(environment)
    table_name = required_environment_value(environment, TABLE_NAME_ENVIRONMENT_VARIABLE)
    queue_url = required_environment_value(environment, OUTBOUND_QUEUE_URL_ENVIRONMENT_VARIABLE)
    inbox_id = environment.get(INBOX_ID_ENVIRONMENT_VARIABLE) or procedure_path.stem
    queue_is_fifo = environment.get(OUTBOUND_QUEUE_FIFO_ENVIRONMENT_VARIABLE, "").lower() == "true"
    if table is None or sqs_client is None:
        import boto3

        table = table if table is not None else boto3.resource("dynamodb").Table(table_name)
        sqs_client = sqs_client if sqs_client is not None else boto3.client("sqs")

    notice_handlers = list(approval_handlers or [])
    configured_reference = environment.get(APPROVAL_HANDLER_ENVIRONMENT_VARIABLE)
    if configured_reference:
        notice_handlers.append(resolve_approval_handler(configured_reference))
    run_options.setdefault(
        "operation_registry",
        build_default_operation_registry(approval_dispatcher=ApprovalDispatcher(notice_handlers)),
    )
    carry_setting = environment.get(POLICY_HISTORY_ACROSS_EXECUTIONS_ENVIRONMENT_VARIABLE, "true")
    if carry_setting.strip().lower() not in ("true", "false"):
        raise LambdaHandlerConfigurationError(
            f"Set {POLICY_HISTORY_ACROSS_EXECUTIONS_ENVIRONMENT_VARIABLE} to true or false."
        )
    run_options.setdefault(
        "carry_policy_history_across_executions", carry_setting.strip().lower() == "true"
    )
    from tactus.policy.operator_policy_sources import with_hosted_operator_policy

    run_options["runtime_options"] = with_hosted_operator_policy(
        run_options.get("runtime_options"), environment
    )
    return create_reactive_durable_handler(
        procedure_path,
        store=DynamoDbReactiveStore(
            table,
            inbox_id,
            tenant_scope=environment.get(TENANT_SCOPE_ENVIRONMENT_VARIABLE) or None,
            require_tenant_scope=tenant_scope_is_required(environment=environment),
        ),
        sink=SqsOutboundSink(sqs_client, queue_url, fifo_queue=queue_is_fifo),
        **run_options,
    )


_cached_handler: Optional[Callable[[Any, Any], Any]] = None


def environment_configured_reactive_handler() -> Callable[[Any, Any], Any]:
    global _cached_handler
    if _cached_handler is None:
        _cached_handler = build_reactive_handler_from_environment()
    return _cached_handler


def handler(event: Any, context: Any) -> Any:
    """Lambda entry point. Tactus loads on the first invocation, not during Lambda's init phase."""
    return environment_configured_reactive_handler()(event, context)
