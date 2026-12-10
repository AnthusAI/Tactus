"""Ready-made entry point for deploying a Tactus procedure as a Lambda durable function.

Point the function handler at tactus.adapters.aws_durable.lambda_handler.handler and set
TACTUS_PROCEDURE_PATH to the procedure file packaged with the function (relative paths
resolve against LAMBDA_TASK_ROOT, then the working directory). The invocation event is the
procedure input. Set TACTUS_APPROVAL_HANDLER to "package.module:callable" to deliver each
approval notice to your own channel; the callable receives an ApprovalNotice. Set
TACTUS_OPERATOR_POLICY_PATH to a Dogwood policy file packaged with the function to give every
run an operator policy (resolved like TACTUS_PROCEDURE_PATH).
"""

import importlib
import os
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from tactus.adapters.model_key_secret import load_model_key_from_secret_when_configured
from tactus.adapters.aws_durable.approval_channel import ApprovalDispatcher, ApprovalNotice
from tactus.adapters.aws_durable.errors import DurableAdapterError

PROCEDURE_PATH_ENVIRONMENT_VARIABLE = "TACTUS_PROCEDURE_PATH"
APPROVAL_HANDLER_ENVIRONMENT_VARIABLE = "TACTUS_APPROVAL_HANDLER"
LAMBDA_TASK_ROOT_ENVIRONMENT_VARIABLE = "LAMBDA_TASK_ROOT"

ApprovalNoticeHandler = Callable[[ApprovalNotice], None]


class LambdaHandlerConfigurationError(DurableAdapterError):
    """The deployed function is missing or has an invalid Tactus handler configuration."""


def resolve_procedure_path(environment: Mapping[str, str]) -> Path:
    configured_path = environment.get(PROCEDURE_PATH_ENVIRONMENT_VARIABLE)
    if not configured_path:
        raise LambdaHandlerConfigurationError(
            f"Set {PROCEDURE_PATH_ENVIRONMENT_VARIABLE} to the procedure file packaged "
            "with this Lambda function."
        )
    candidate_path = Path(configured_path)
    if not candidate_path.is_absolute():
        task_root = environment.get(LAMBDA_TASK_ROOT_ENVIRONMENT_VARIABLE)
        candidate_path = Path(task_root or os.getcwd()) / candidate_path
    if not candidate_path.is_file():
        raise LambdaHandlerConfigurationError(
            f"{PROCEDURE_PATH_ENVIRONMENT_VARIABLE} points to {candidate_path}, "
            "which is not a file."
        )
    return candidate_path


def resolve_approval_handler(handler_reference: str) -> ApprovalNoticeHandler:
    module_name, separator, attribute_name = handler_reference.partition(":")
    if not separator or not module_name or not attribute_name:
        raise LambdaHandlerConfigurationError(
            f"{APPROVAL_HANDLER_ENVIRONMENT_VARIABLE} must look like "
            f"'package.module:callable', got '{handler_reference}'."
        )
    try:
        approval_handler = getattr(importlib.import_module(module_name), attribute_name)
    except (ImportError, AttributeError) as resolution_error:
        raise LambdaHandlerConfigurationError(
            f"Cannot load approval handler '{handler_reference}': {resolution_error}"
        ) from resolution_error
    if not callable(approval_handler):
        raise LambdaHandlerConfigurationError(
            f"Approval handler '{handler_reference}' is not callable."
        )
    return approval_handler


def build_handler_from_environment(
    environment: Optional[Mapping[str, str]] = None,
    approval_handlers: Optional[list] = None,
    **run_options: Any,
) -> Callable[[Any, Any], Any]:
    from tactus.adapters.aws_durable.handler import create_durable_handler
    from tactus.adapters.aws_durable.operations import build_default_operation_registry

    from tactus.policy.host_logging import send_policy_decisions_to_the_host_log

    send_policy_decisions_to_the_host_log()
    environment = os.environ if environment is None else environment
    load_model_key_from_secret_when_configured(environment)
    procedure_path = resolve_procedure_path(environment)
    notice_handlers = list(approval_handlers or [])
    configured_reference = environment.get(APPROVAL_HANDLER_ENVIRONMENT_VARIABLE)
    if configured_reference:
        notice_handlers.append(resolve_approval_handler(configured_reference))
    run_options.setdefault(
        "operation_registry",
        build_default_operation_registry(approval_dispatcher=ApprovalDispatcher(notice_handlers)),
    )
    from tactus.policy.operator_policy_sources import with_hosted_operator_policy

    run_options["runtime_options"] = with_hosted_operator_policy(
        run_options.get("runtime_options"), environment
    )
    return create_durable_handler(procedure_path, **run_options)


_cached_handler: Optional[Callable[[Any, Any], Any]] = None


def environment_configured_handler() -> Callable[[Any, Any], Any]:
    global _cached_handler
    if _cached_handler is None:
        _cached_handler = build_handler_from_environment()
    return _cached_handler


def handler(event: Any, context: Any) -> Any:
    """Lambda entry point. Tactus loads on the first invocation, not during Lambda's init phase."""
    return environment_configured_handler()(event, context)
