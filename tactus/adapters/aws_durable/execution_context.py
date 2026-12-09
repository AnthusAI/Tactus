"""Execution context that runs Tactus checkpoints as AWS durable operations."""

import contextlib
import logging
from typing import Any, Callable, Dict, Iterator, List, Optional

from aws_durable_execution_sdk_python.exceptions import SuspendExecution

from tactus.adapters.aws_durable.errors import AWS_DURABLE_STEP_PAYLOAD_LIMIT_BYTES
from tactus.adapters.aws_durable.operations import (
    CheckpointRequest,
    DurableOperationRegistry,
    build_default_operation_registry,
)
from tactus.adapters.memory import MemoryStorage
from tactus.core.execution_context import BaseExecutionContext

logger = logging.getLogger(__name__)

PROTECTED_CALL_GUARD_LUA = """
local original_pcall = pcall
local original_xpcall = xpcall
local function finish(raise_if_suspended, succeeded, ...)
    if not succeeded then
        raise_if_suspended()
    end
    return succeeded, ...
end
return function(raise_if_suspended)
    pcall = function(...)
        return finish(raise_if_suspended, original_pcall(...))
    end
    xpcall = function(...)
        return finish(raise_if_suspended, original_xpcall(...))
    end
end
"""


class DurableContextScope:
    """Shared state for one durable execution across a root context and its child contexts.

    It tracks which DurableContext is current, and remembers a suspension the SDK raised so
    that procedure code which caught it with pcall cannot keep running past it.
    """

    def __init__(
        self,
        root_durable_context: Any,
        operation_registry: Optional[DurableOperationRegistry] = None,
        payload_limit_bytes: int = AWS_DURABLE_STEP_PAYLOAD_LIMIT_BYTES,
    ):
        self.operation_registry = operation_registry or build_default_operation_registry()
        self.payload_limit_bytes = payload_limit_bytes
        self._durable_context_stack: List[Any] = [root_durable_context]
        self.pending_suspension: Optional[SuspendExecution] = None

    @property
    def current_durable_context(self) -> Any:
        return self._durable_context_stack[-1]

    @contextlib.contextmanager
    def entered(self, child_durable_context: Any) -> Iterator[None]:
        self._durable_context_stack.append(child_durable_context)
        try:
            yield
        finally:
            self._durable_context_stack.pop()

    def record_suspension(self, suspension: SuspendExecution) -> None:
        if self.pending_suspension is None:
            self.pending_suspension = suspension

    def raise_if_suspended(self) -> None:
        if self.pending_suspension is not None:
            raise self.pending_suspension

    def execution_context_factory(self) -> Callable[..., "DurableExecutionContext"]:
        """Factory for TactusRuntime that binds each new context to the current DurableContext."""

        def create_execution_context(**base_context_arguments: Any) -> "DurableExecutionContext":
            base_context_arguments["storage_backend"] = (
                base_context_arguments.get("storage_backend") or MemoryStorage()
            )
            return DurableExecutionContext(
                durable_context=self.current_durable_context,
                scope=self,
                **base_context_arguments,
            )

        return create_execution_context


class DurableExecutionContext(BaseExecutionContext):
    """ExecutionContext whose checkpoints are saved by a DurableContext.

    Step names are the position of the checkpoint within its durable context plus its
    type, so a replay reaches the same names in the same order. A checkpoint reached while
    another durable operation is running is part of that operation and runs inline.
    """

    def __init__(self, durable_context: Any, scope: DurableContextScope, **base_context_arguments):
        super().__init__(**base_context_arguments)
        self.durable_context = durable_context
        self.scope = scope
        self._operation_ordinal = 0
        self._durable_operation_depth = 0

    @property
    def payload_limit_bytes(self) -> int:
        return self.scope.payload_limit_bytes

    @contextlib.contextmanager
    def inside_durable_operation(self) -> Iterator[None]:
        self._durable_operation_depth += 1
        previous_checkpoint_flag = self._inside_checkpoint
        self._inside_checkpoint = True
        try:
            yield
        finally:
            self._inside_checkpoint = previous_checkpoint_flag
            self._durable_operation_depth -= 1

    @contextlib.contextmanager
    def inside_child_durable_context(self, child_durable_context: Any) -> Iterator[None]:
        """Name and run checkpoints as operations of a child context, for the length of the block.

        Unlike a sub-procedure, the code in the block keeps using this same execution context, so
        its checkpoints are real durable operations of the child (a callback inside it can suspend
        the execution) and their names start again from zero.
        """
        outer_durable_context = self.durable_context
        outer_operation_ordinal = self._operation_ordinal
        self.durable_context = child_durable_context
        self._operation_ordinal = 0
        try:
            with self.scope.entered(child_durable_context):
                yield
        finally:
            self.durable_context = outer_durable_context
            self._operation_ordinal = outer_operation_ordinal

    def checkpoint(
        self,
        fn: Callable[[], Any],
        checkpoint_type: str,
        source_info: Optional[Dict[str, Any]] = None,
    ) -> Any:
        self.scope.raise_if_suspended()
        if self._durable_operation_depth > 0:
            return fn()

        step_name = f"{self._operation_ordinal:05d}_{checkpoint_type}"
        self._operation_ordinal += 1
        request = CheckpointRequest(
            step_name=step_name,
            checkpoint_type=checkpoint_type,
            function_to_run=fn,
            source_info=source_info,
        )
        strategy = self.scope.operation_registry.strategy_for(checkpoint_type)
        try:
            return strategy(self, request)
        except SuspendExecution as suspension:
            self.scope.record_suspension(suspension)
            raise

    def set_lua_sandbox(self, lua_sandbox: Any) -> None:
        super().set_lua_sandbox(lua_sandbox)
        install_suspension_guard(lua_sandbox, self.scope)

    def checkpoint_clear_all(self) -> None:
        raise NotImplementedError("Durable checkpoints are owned by the AWS durable execution")

    def checkpoint_clear_after(self, position: int) -> None:
        raise NotImplementedError("Durable checkpoints are owned by the AWS durable execution")


def install_suspension_guard(lua_sandbox: Any, scope: DurableContextScope) -> None:
    """Make pcall and xpcall re-raise a durable suspension instead of returning it as an error."""
    install_guard = lua_sandbox.lua.execute(PROTECTED_CALL_GUARD_LUA)
    install_guard(scope.raise_if_suspended)
