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

This is an ordinary Lambda function, not a durable function. It is fed by an SQS FIFO queue
whose MessageGroupId is the session id, which makes each session handle one event at a time.
Each SQS message body, or a direct invocation, is {"session_id": "...", "input": {...}}.
On a failure the response lists the failed message and every later message in the batch, so
SQS redelivers them in order and, after the queue's retry limit, moves them to its dead-letter
queue. A redelivered event runs again, so the
procedure must ignore an event id it has handled, as examples/87 does.
"""

import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional

from tactus.session.dynamodb_storage import DynamoDbSessionStorage
from tactus.session.short_run_host import ShortRunHost

PROCEDURE_PATH_ENVIRONMENT_VARIABLE = "TACTUS_PROCEDURE_PATH"
SESSION_TABLE_ENVIRONMENT_VARIABLE = "TACTUS_SESSION_TABLE"
CLOCK_INPUT_ENVIRONMENT_VARIABLE = "TACTUS_CLOCK_INPUT_NAME"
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


def open_session_table(table_name: str) -> Any:
    import boto3

    return boto3.resource("dynamodb").Table(table_name)


def read_secret_string(secret_id: str) -> str:
    import boto3

    return boto3.client("secretsmanager").get_secret_value(SecretId=secret_id)["SecretString"]


def load_model_key_from_secret_when_configured(
    environment: Dict[str, str], secret_reader: Callable[[str], str] = read_secret_string
) -> None:
    secret_id = environment.get(MODEL_KEY_SECRET_ENVIRONMENT_VARIABLE)
    if secret_id and not environment.get(MODEL_KEY_ENVIRONMENT_VARIABLE):
        environment[MODEL_KEY_ENVIRONMENT_VARIABLE] = secret_reader(secret_id)


def build_handler(
    procedure_path: Path,
    session_table: Any,
    clock_input_name: Optional[str] = DEFAULT_CLOCK_INPUT_NAME,
    clock: Callable[[], float] = time.time,
    **host_options: Any,
) -> Callable[[Any, Any], Dict[str, Any]]:
    short_run_host = ShortRunHost(
        procedure_path, DynamoDbSessionStorage(session_table), **host_options
    )

    def handle_one_message(message: Mapping[str, Any]) -> Dict[str, Any]:
        session_id = message["session_id"]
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
                return {
                    "batchItemFailures": [
                        {"itemIdentifier": unhandled["messageId"]} for unhandled in unhandled_records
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
    return build_handler(
        resolve_procedure_path(environment),
        open_session_table(table_name),
        clock_input_name=environment.get(CLOCK_INPUT_ENVIRONMENT_VARIABLE, DEFAULT_CLOCK_INPUT_NAME),
        **host_options,
    )


_cached_handler: Optional[Callable[[Any, Any], Dict[str, Any]]] = None


def __getattr__(attribute_name: str) -> Any:
    global _cached_handler
    if attribute_name == "handler":
        if _cached_handler is None:
            _cached_handler = build_handler_from_environment()
        return _cached_handler
    raise AttributeError(f"module {__name__!r} has no attribute {attribute_name!r}")
