"""
Tool Handle - Callable wrapper for direct tool invocation.

Provides OOP-style tool access where tool() returns a callable handle
that can be invoked directly without going through an agent.
"""

import asyncio
import logging
from typing import Any, Callable, Optional, TYPE_CHECKING

from tactus.utils.asyncio_helpers import clear_closed_event_loop

if TYPE_CHECKING:
    from tactus.primitives.tool import ToolPrimitive

logger = logging.getLogger(__name__)


class ToolHandle:
    """
    Callable wrapper around a tool for direct invocation.

    Returned by tool() for Lua-defined tools and Tool.get() for external tools.
    Can be called directly from Lua: result = handle({args})

    Example (Lua):
        local calculate_tip = tool({...}, function(args) ... end)
        local result = calculate_tip({bill_amount = 50, tip_percentage = 20})
    """

    def __init__(
        self,
        name: str,
        implementation_function: Callable,
        tool_primitive: Optional["ToolPrimitive"] = None,
        is_async: bool = False,
        record_calls: bool = True,
    ):
        """
        Initialize a tool handle.

        Args:
            name: Tool name for tracking/logging
            implementation_function: The actual function to execute
            tool_primitive: Optional ToolPrimitive for call recording
            is_async: Whether the implementation function is async (for MCP tools)
        """
        self.name = name
        self.implementation_function = implementation_function
        self.tool_primitive = tool_primitive
        self.is_async = is_async
        self.record_calls = record_calls

        logger.debug("ToolHandle created for '%s' (async=%s)", name, is_async)

    def _has_tool_primitive(self) -> bool:
        return self.tool_primitive is not None

    def _normalize_tool_arguments(self, tool_arguments: Any) -> Any:
        """
        Convert a Lua table or mapping-like input to a plain Python dict when possible.
        """
        if tool_arguments is None:
            return {}

        if hasattr(tool_arguments, "items"):
            return self._lua_table_to_dict(tool_arguments)

        return tool_arguments

    def call(self, args: dict[str, Any]) -> Any:
        """
        Execute the tool with given arguments.

        Args:
            args: Dictionary of arguments to pass to the tool

        Returns:
            Tool result

        Example (Lua):
            local result = my_tool:call({arg1 = "value"})
        """
        from tactus.reactive.rule_condition_guard import refuse_while_evaluating_rule_condition

        refuse_while_evaluating_rule_condition(f"Calling tool '{self.name}'")
        logger.debug("ToolHandle.call('%s') with args: %s", self.name, args)
        normalized_arguments = self._normalize_tool_arguments(args)
        from tactus.policy.procedure_code_policy import run_under_the_current_procedure_policy
        from tactus.policy.vocabulary import TOOL_ACTION_GROUP

        return run_under_the_current_procedure_policy(
            action_name=self.name,
            action_group=TOOL_ACTION_GROUP,
            input_arguments=(
                normalized_arguments if isinstance(normalized_arguments, dict) else {}
            ),
            perform_action=lambda: self._call_without_policy(normalized_arguments),
        )

    def _call_without_policy(self, normalized_arguments: Any) -> Any:
        try:

            # Execute the implementation
            # Try **kwargs first (MCP tool wrappers), fall back to single-arg
            # call (Lua-defined tool handlers that expect an args dict).
            if self.is_async or asyncio.iscoroutinefunction(self.implementation_function):
                result = self._run_async(normalized_arguments)
            elif isinstance(normalized_arguments, dict):
                try:
                    result = self.implementation_function(**normalized_arguments)
                except TypeError:
                    result = self.implementation_function(normalized_arguments)
            else:
                result = self.implementation_function(normalized_arguments)

            # Record the call for tracking
            if self.tool_primitive and self.record_calls:
                self.tool_primitive.record_call(self.name, normalized_arguments, result)

            logger.debug("ToolHandle.call('%s') returned: %s", self.name, result)
            return result

        except Exception as error:
            logger.error(
                "ToolHandle.call('%s') failed: %s",
                self.name,
                error,
                exc_info=True,
            )
            raise

    def __call__(self, args: dict[str, Any]) -> Any:
        """
        Make handle callable for shorthand syntax.

        Example (Lua):
            local result = my_tool({arg1 = "value"})
        """
        return self.call(args)

    def called(self) -> bool:
        """
        Check if this tool has been called at least once.

        Returns:
            True if tool was called, False otherwise

        Example (Lua):
            if done.called() then
                Log.info("Task completed!")
            end
        """
        if not self._has_tool_primitive():
            logger.warning("ToolHandle.called('%s'): No tool_primitive attached", self.name)
            return False

        result = self.tool_primitive.called(self.name)
        logger.debug("ToolHandle.called('%s') = %s", self.name, result)
        return result

    def last_call(self) -> Optional[dict[str, Any]]:
        """
        Get the last call record for this tool.

        Returns:
            Dictionary with 'name', 'args', 'result' or None if never called

        Example (Lua):
            local call = multiply.last_call()
            if call then
                Log.info("Last multiply: " .. call.args.a .. " * " .. call.args.b)
            end
        """
        if not self._has_tool_primitive():
            logger.warning("ToolHandle.last_call('%s'): No tool_primitive attached", self.name)
            return None

        result = self.tool_primitive.last_call(self.name)
        logger.debug("ToolHandle.last_call('%s') = %s", self.name, result)
        return result

    def last_result(self) -> Any:
        """
        Get the result from the last call to this tool.

        Returns:
            Result value from last call, or None if never called

        Example (Lua):
            local answer = done.last_result()
            return { result = answer }
        """
        if not self._has_tool_primitive():
            logger.warning("ToolHandle.last_result('%s'): No tool_primitive attached", self.name)
            return None

        result = self.tool_primitive.last_result(self.name)
        logger.debug("ToolHandle.last_result('%s') = %s", self.name, result)
        return result

    def call_count(self) -> int:
        """
        Get the number of times this tool has been called.

        Returns:
            Number of calls (0 if never called)

        Example (Lua):
            local count = multiply.call_count()
            Log.info("Multiply was called " .. count .. " times")
        """
        if not self._has_tool_primitive():
            logger.warning("ToolHandle.call_count('%s'): No tool_primitive attached", self.name)
            return 0

        # Count all calls with this tool name
        count = sum(1 for call in self.tool_primitive._tool_calls if call.name == self.name)
        logger.debug("ToolHandle.call_count('%s') = %s", self.name, count)
        return count

    def reset(self) -> None:
        """
        Clear all recorded calls for this tool.

        This is useful when reusing the same tool handle in multiple sequential
        operations within a single procedure, allowing called() checks to work
        independently for each operation.

        Example (Lua):
            -- First agent uses done
            agent1()
            if done.called() then
                Log.info("Agent 1 completed")
            end

            -- Reset for second agent
            done.reset()

            -- Second agent uses done independently
            agent2()
            if done.called() then
                Log.info("Agent 2 completed")
            end
        """
        if not self._has_tool_primitive():
            logger.warning("ToolHandle.reset('%s'): No tool_primitive attached", self.name)
            return

        # Remove all calls for this tool
        self.tool_primitive._tool_calls = [
            call for call in self.tool_primitive._tool_calls if call.name != self.name
        ]
        logger.debug("ToolHandle.reset('%s'): Cleared all call records", self.name)

    def _run_async(self, args: dict[str, Any]) -> Any:
        """
        Run async function from sync context.

        Handles the complexity of running async code from Lua's sync context.
        """
        try:
            asyncio.get_running_loop()
            # A loop is already running (we're inside an async context driven by
            # Tactus/the procedure executor).  Use a dedicated thread with its own
            # fresh event loop so that asyncio.gather inside the coroutine runs to
            # TRUE completion.  nest_asyncio's re-entrant run_until_complete can
            # return prematurely when long-running concurrent tasks are involved —
            # e.g. it exits as soon as the first gather branch finishes, leaving
            # the other branch orphaned.
            return self._run_async_in_thread(args)
        except RuntimeError:
            # No event loop running - safe to use asyncio.run() directly.
            clear_closed_event_loop()
            if isinstance(args, dict):
                try:
                    return asyncio.run(self.implementation_function(**args))
                except TypeError:
                    return asyncio.run(self.implementation_function(args))
            else:
                return asyncio.run(self.implementation_function(args))

    def _lua_table_to_dict(self, lua_table: Any) -> Any:
        """Convert a Lua table to Python dict recursively."""
        if lua_table is None:
            return {}

        if not hasattr(lua_table, "items"):
            return lua_table

        result = {}
        for key, value in lua_table.items():
            if hasattr(value, "items"):
                result[key] = self._lua_table_to_dict(value)
            else:
                result[key] = value
        return result

    def _run_async_in_thread(self, args: dict[str, Any]) -> Any:
        import threading

        thread_result = {"value": None, "exception": None}

        def run_in_thread():
            try:
                thread_event_loop = asyncio.new_event_loop()
                asyncio.set_event_loop(thread_event_loop)
                try:
                    if isinstance(args, dict):
                        try:
                            thread_result["value"] = thread_event_loop.run_until_complete(
                                self.implementation_function(**args)
                            )
                        except TypeError:
                            thread_result["value"] = thread_event_loop.run_until_complete(
                                self.implementation_function(args)
                            )
                    else:
                        thread_result["value"] = thread_event_loop.run_until_complete(
                            self.implementation_function(args)
                        )
                finally:
                    thread_event_loop.close()
            except Exception as error:
                thread_result["exception"] = error

        worker_thread = threading.Thread(target=run_in_thread)
        worker_thread.start()
        worker_thread.join()

        if thread_result["exception"]:
            raise thread_result["exception"]
        return thread_result["value"]

    def __repr__(self) -> str:
        return f"ToolHandle('{self.name}')"
