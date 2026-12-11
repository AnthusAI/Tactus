"""A ready-made AWS Lambda entry point that handles one event per invocation as a short run.

Point the function handler at tactus.session.lambda_handler.handler and set:
  TACTUS_PROCEDURE_PATH     the procedure file packaged with the function
  TACTUS_SESSION_TABLE      a DynamoDB table with the string keys inbox_id and record_key
  TACTUS_MODEL_KEY_SECRET_ID optional: a Secrets Manager secret whose plain-text value is the
                            OpenAI API key. It is read once per cold start and placed in
                            OPENAI_API_KEY, so the key never sits in the function configuration.
  TACTUS_CLOCK_INPUT_NAME   optional, default now_epoch: the procedure input that receives
                            the current time in seconds when the event does not carry one.
                            Set it to an empty string to turn that off.
  TACTUS_RETRY_DELAY_SECONDS optional, default 30: how soon SQS redelivers a message that
                            failed, instead of after the queue's whole visibility timeout.
  TACTUS_TENANT_SCOPE       optional: a fixed tenant scope for every session this function serves.
  TACTUS_TENANT_SCOPE_EVENT_FIELD optional: the name of a message field that carries the tenant
                            scope. Name a field only when a trusted upstream (an authorizer or
                            the producer that owns the queue) sets it; never one the end caller
                            can write.
  TACTUS_REQUIRE_TENANT_SCOPE optional: 1 to refuse to run without a scope.

This is an ordinary Lambda function, not a durable function. It is fed by an SQS FIFO queue
whose MessageGroupId is the session id, which makes each session handle one event at a time.
Each SQS message body, or a direct invocation, is {"session_id": "...", "input": {...}}.
On a failure the response lists the failed message and every later message in the batch, so
SQS redelivers them in order and, after the queue's retry limit, moves them to its dead-letter
queue. A redelivered event runs again, so the
procedure must ignore an event id it has handled, as examples/87 does.

A failed message is made visible again after TACTUS_RETRY_DELAY_SECONDS rather than after the
queue's visibility timeout, which must cover a whole run and so is long. While a FIFO message
waits, its whole session waits behind it. This matters most during a redeploy: for a few
seconds an instance can run with the new configuration and the old code (or the reverse), fail
before any procedure runs, and then hold the session for the full timeout. A handler that
cannot be built at all fails the same way, so it gets the same short delay.
"""

import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional

from tactus.adapters.model_key_secret import load_model_key_from_secret_when_configured
from tactus.adapters.tenant_scope import (
    TENANT_SCOPE_ENVIRONMENT_VARIABLE,
    tenant_scope_is_required,
)
from tactus.session.dynamodb_storage import DynamoDbSessionStorage
from tactus.session.short_run_host import ShortRunHost

PROCEDURE_PATH_ENVIRONMENT_VARIABLE = "TACTUS_PROCEDURE_PATH"
TENANT_SCOPE_EVENT_FIELD_ENVIRONMENT_VARIABLE = "TACTUS_TENANT_SCOPE_EVENT_FIELD"
SESSION_TABLE_ENVIRONMENT_VARIABLE = "TACTUS_SESSION_TABLE"
CLOCK_INPUT_ENVIRONMENT_VARIABLE = "TACTUS_CLOCK_INPUT_NAME"
RETRY_DELAY_ENVIRONMENT_VARIABLE = "TACTUS_RETRY_DELAY_SECONDS"
DEFAULT_RETRY_DELAY_SECONDS = 30
DEFAULT_CLOCK_INPUT_NAME = "now_epoch"
LAMBDA_TASK_ROOT_ENVIRONMENT_VARIABLE = "LAMBDA_TASK_ROOT"
MODEL_KEY_SECRET_ENVIRONMENT_VARIABLE = "TACTUS_MODEL_KEY_SECRET_ID"
MODEL_KEY_ENVIRONMENT_VARIABLE = "OPENAI_API_KEY"

logger = logging.getLogger(__name__)


class ShortRunHandlerConfigurationError(RuntimeError):
    pass


def resolve_procedure_path(environment: Mapping[str, str]) -> Path:
    configured_path = environment.get(PROCEDURE_PATH_ENVIRONMENT_VARIABLE)
    if not configured_path:
        raise ShortRunHandlerConfigurationError(
            f"Set {PROCEDURE_PATH_ENVIRONMENT_VARIABLE} to the procedure file packaged with this function."
        )
    candidate_path = Path(configured_path)
    if not candidate_path.is_absolute():
        task_root = environment.get(LAMBDA_TASK_ROOT_ENVIRONMENT_VARIABLE)
        candidate_path = Path(task_root or os.getcwd()) / candidate_path
    if not candidate_path.is_file():
        raise ShortRunHandlerConfigurationError(f"{candidate_path} is not a file.")
    return candidate_path


def queue_url_of_event_source(event_source_arn: str) -> Optional[str]:
    """https://sqs.<region>.amazonaws.com/<account>/<name> for arn:aws:sqs:<region>:<account>:<name>."""
    arn_parts = (event_source_arn or "").split(":")
    if len(arn_parts) != 6 or arn_parts[2] != "sqs":
        return None
    _, partition, _, region, account, queue_name = arn_parts
    domain = "amazonaws.com.cn" if partition == "aws-cn" else "amazonaws.com"
    return f"https://sqs.{region}.{domain}/{account}/{queue_name}"


def retry_delay_seconds_from(environment: Mapping[str, str]) -> int:
    configured_delay = environment.get(RETRY_DELAY_ENVIRONMENT_VARIABLE)
    if configured_delay in (None, ""):
        return DEFAULT_RETRY_DELAY_SECONDS
    try:
        return max(0, min(int(configured_delay), 12 * 3600))
    except ValueError:
        logger.warning(
            "%s=%r is not a whole number of seconds; using %d",
            RETRY_DELAY_ENVIRONMENT_VARIABLE,
            configured_delay,
            DEFAULT_RETRY_DELAY_SECONDS,
        )
        return DEFAULT_RETRY_DELAY_SECONDS


def make_records_visible_again_soon(
    sqs_records: list, retry_delay_seconds: int, sqs_client: Any = None
) -> None:
    """Shorten the wait before SQS redelivers these records. Best effort: on any error the
    records keep the queue's visibility timeout, as before."""
    for record in sqs_records:
        queue_url = queue_url_of_event_source(record.get("eventSourceARN", ""))
        receipt_handle = record.get("receiptHandle")
        if queue_url is None or not receipt_handle:
            continue
        try:
            if sqs_client is None:
                import boto3

                sqs_client = boto3.client("sqs")
            sqs_client.change_message_visibility(
                QueueUrl=queue_url,
                ReceiptHandle=receipt_handle,
                VisibilityTimeout=retry_delay_seconds,
            )
        except Exception:
            logger.warning(
                "Could not shorten the redelivery delay of message %s; it waits for the "
                "queue's visibility timeout",
                record.get("messageId"),
                exc_info=True,
            )


def open_session_table(table_name: str) -> Any:
    import boto3

    return boto3.resource("dynamodb").Table(table_name)


def build_handler(
    procedure_path: Path,
    session_table: Any,
    clock_input_name: Optional[str] = DEFAULT_CLOCK_INPUT_NAME,
    clock: Callable[[], float] = time.time,
    retry_delay_seconds: Optional[int] = DEFAULT_RETRY_DELAY_SECONDS,
    sqs_client: Any = None,
    tenant_scope: Optional[str] = None,
    tenant_scope_event_field: Optional[str] = None,
    require_tenant_scope: bool = False,
    **host_options: Any,
) -> Callable[[Any, Any], Dict[str, Any]]:
    if tenant_scope is not None and tenant_scope_event_field:
        raise ShortRunHandlerConfigurationError(
            "Set a fixed tenant scope or a tenant scope event field, not both."
        )
    if (
        tenant_scope_is_required(require_tenant_scope)
        and not tenant_scope
        and not tenant_scope_event_field
    ):
        raise ShortRunHandlerConfigurationError(
            f"A tenant scope is required: set {TENANT_SCOPE_ENVIRONMENT_VARIABLE} or "
            f"{TENANT_SCOPE_EVENT_FIELD_ENVIRONMENT_VARIABLE}."
        )
    short_run_host_by_scope: Dict[Optional[str], ShortRunHost] = {}

    def short_run_host_for(message: Mapping[str, Any]) -> ShortRunHost:
        scope = tenant_scope
        if tenant_scope_event_field:
            scope = message.get(tenant_scope_event_field)
            if not isinstance(scope, str) or not scope:
                raise ValueError(f"the message has no {tenant_scope_event_field!r} tenant scope")
        if scope not in short_run_host_by_scope:
            short_run_host_by_scope[scope] = ShortRunHost(
                procedure_path,
                DynamoDbSessionStorage(
                    session_table, tenant_scope=scope, require_tenant_scope=require_tenant_scope
                ),
                **host_options,
            )
        return short_run_host_by_scope[scope]

    def handle_one_message(message: Mapping[str, Any]) -> Dict[str, Any]:
        session_id = message["session_id"]
        short_run_host = short_run_host_for(message)
        procedure_input = dict(message.get("input") or {})
        if clock_input_name and clock_input_name not in procedure_input:
            procedure_input[clock_input_name] = int(clock())
        outcome = short_run_host.handle(session_id, procedure_input)
        if outcome.completed:
            logger.info("session %s outcome: %s", session_id, json.dumps(outcome.to_document()))
        else:
            logger.error("session %s failed: %s", session_id, outcome.error)
        return outcome.to_document()

    def handler(event: Any, context: Any) -> Dict[str, Any]:
        sqs_records = event.get("Records") if isinstance(event, dict) else None
        if sqs_records is None:
            return handle_one_message(event)
        for record_index, record in enumerate(sqs_records):
            try:
                outcome = handle_one_message(json.loads(record["body"]))
                handled_cleanly = outcome["status"] == "COMPLETED"
            except Exception:
                logger.exception("message %s raised", record.get("messageId"))
                handled_cleanly = False
            if not handled_cleanly:
                unhandled_records = sqs_records[record_index:]
                if retry_delay_seconds is not None:
                    make_records_visible_again_soon(
                        unhandled_records, retry_delay_seconds, sqs_client
                    )
                return {
                    "batchItemFailures": [
                        {"itemIdentifier": unhandled["messageId"]}
                        for unhandled in unhandled_records
                    ]
                }
        return {"batchItemFailures": []}

    return handler


def build_handler_from_environment(
    environment: Optional[Mapping[str, str]] = None, **host_options: Any
) -> Callable[[Any, Any], Dict[str, Any]]:
    from tactus.policy.host_logging import send_policy_decisions_to_the_host_log

    send_policy_decisions_to_the_host_log()
    environment = os.environ if environment is None else environment
    load_model_key_from_secret_when_configured(environment)
    table_name = environment.get(SESSION_TABLE_ENVIRONMENT_VARIABLE)
    if not table_name:
        raise ShortRunHandlerConfigurationError(
            f"Set {SESSION_TABLE_ENVIRONMENT_VARIABLE} to the DynamoDB table name."
        )
    from tactus.policy.operator_policy_sources import with_hosted_operator_policy

    host_options["runtime_options"] = with_hosted_operator_policy(
        host_options.get("runtime_options"), environment
    )
    host_options.setdefault("retry_delay_seconds", retry_delay_seconds_from(environment))
    host_options.setdefault(
        "tenant_scope", environment.get(TENANT_SCOPE_ENVIRONMENT_VARIABLE) or None
    )
    host_options.setdefault(
        "tenant_scope_event_field",
        environment.get(TENANT_SCOPE_EVENT_FIELD_ENVIRONMENT_VARIABLE) or None,
    )
    host_options.setdefault(
        "require_tenant_scope", tenant_scope_is_required(environment=environment)
    )
    return build_handler(
        resolve_procedure_path(environment),
        open_session_table(table_name),
        clock_input_name=environment.get(
            CLOCK_INPUT_ENVIRONMENT_VARIABLE, DEFAULT_CLOCK_INPUT_NAME
        ),
        **host_options,
    )


_cached_handler: Optional[Callable[[Any, Any], Dict[str, Any]]] = None


def handler_building_on_first_message(event: Any, context: Any) -> Dict[str, Any]:
    """Build the handler on the first message; if that fails, retry its messages soon."""
    global _cached_handler
    if _cached_handler is None:
        try:
            _cached_handler = build_handler_from_environment()
        except Exception:
            sqs_records = event.get("Records") if isinstance(event, dict) else None
            if sqs_records:
                logger.exception(
                    "The short-run handler could not be built; its messages will be retried"
                )
                make_records_visible_again_soon(sqs_records, retry_delay_seconds_from(os.environ))
            raise
    return _cached_handler(event, context)


def __getattr__(attribute_name: str) -> Any:
    if attribute_name == "handler":
        return handler_building_on_first_message
    raise AttributeError(f"module {__name__!r} has no attribute {attribute_name!r}")
