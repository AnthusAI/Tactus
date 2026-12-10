"""Entry points that run a Tactus procedure inside an AWS Lambda durable execution."""

import logging
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Union

from aws_durable_execution_sdk_python import durable_execution

from tactus.adapters.aws_durable.bridge import run_coroutine_to_completion
from tactus.adapters.aws_durable.errors import (
    AWS_DURABLE_STEP_PAYLOAD_LIMIT_BYTES,
    DurableProcedureFailedError,
)
from tactus.adapters.aws_durable.execution_context import DurableContextScope
from tactus.adapters.aws_durable.operations import DurableOperationRegistry
from tactus.adapters.aws_durable.policy_history import policy_history_runtime_configurator
from tactus.adapters.memory import MemoryStorage
from tactus.core.runtime import TactusRuntime

logger = logging.getLogger(__name__)

RuntimeConfigurator = Callable[[TactusRuntime, DurableContextScope], None]


def run_procedure_durably(
    source: str,
    durable_context: Any,
    input_data: Optional[Dict[str, Any]] = None,
    *,
    procedure_id: str = "durable-procedure",
    source_file_path: Optional[str] = None,
    operation_registry: Optional[DurableOperationRegistry] = None,
    payload_limit_bytes: int = AWS_DURABLE_STEP_PAYLOAD_LIMIT_BYTES,
    runtime_configurator: Optional[RuntimeConfigurator] = None,
    runtime_options: Optional[Dict[str, Any]] = None,
    keep_policy_history: bool = True,
) -> Any:
    """Run Lua procedure source under a DurableContext and return the procedure result.

    runtime_configurator is called with the new runtime and the scope before execution so
    that extensions can attach host services. A durable suspension raised anywhere inside
    the procedure, even one a Lua pcall caught, is re-raised after the runtime returns.
    """
    scope = DurableContextScope(durable_context, operation_registry, payload_limit_bytes)
    runtime = TactusRuntime(
        procedure_id=procedure_id,
        storage_backend=MemoryStorage(),
        execution_context_factory=scope.execution_context_factory(),
        source_file_path=source_file_path,
        **(runtime_options or {}),
    )
    if keep_policy_history:
        runtime_configurator = policy_history_runtime_configurator(runtime_configurator)
    if runtime_configurator is not None:
        runtime_configurator(runtime, scope)

    execution_result = run_coroutine_to_completion(
        lambda: runtime.execute(source=source, context=dict(input_data or {}), format="lua")
    )
    scope.raise_if_suspended()

    if not execution_result.get("success"):
        failure_description = execution_result.get("error") or execution_result.get("status")
        raise DurableProcedureFailedError(
            f"Procedure '{procedure_id}' did not complete: {failure_description}"
        )
    return execution_result.get("result")


def create_durable_handler(
    procedure_source_or_path: Union[str, Path],
    *,
    procedure_id: Optional[str] = None,
    source_file_path: Optional[str] = None,
    **run_options: Any,
) -> Callable[[Any, Any], Any]:
    """Build a Lambda handler, wrapped by the SDK's durable_execution decorator.

    A Path is read as the procedure file; a string is used as the procedure source.
    """
    if isinstance(procedure_source_or_path, Path):
        source_file_path = str(procedure_source_or_path.resolve())
        source = procedure_source_or_path.read_text()
        procedure_id = procedure_id or procedure_source_or_path.stem
    else:
        source = procedure_source_or_path

    @durable_execution
    def handler(event: Any, durable_context: Any) -> Any:
        return run_procedure_durably(
            source,
            durable_context,
            event if isinstance(event, dict) else {},
            procedure_id=procedure_id or "durable-procedure",
            source_file_path=source_file_path,
            **run_options,
        )

    return handler
