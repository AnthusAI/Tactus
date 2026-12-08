"""
The boundary between procedure Lua code and host Python objects.

Every read or write that Lua code performs on a Python object passes through
LuaObjectBoundary. The rule is allow-listing rather than block-listing:

- A Tactus runtime object is readable only through the attribute names listed
  for its class, either in RUNTIME_OBJECT_READABLE_ATTRIBUTE_NAMES or in a
  ``lua_readable_attribute_names`` class attribute (for host applications that
  hand their own objects to procedures).
- Plain Python containers that reach Lua can be read by key only, and Python
  lists are indexed from 1 like Lua arrays.
- Every other Python object is opaque: Lua can hold it and pass it back to
  Python, but cannot read from it.
- Lua code can never assign to an attribute or item of a Python object.

Values that cross into Lua are converted to plain data: dicts, lists, tuples
and sets become Lua tables, Python callables are wrapped so that what they
return is converted the same way, and allow-listed runtime objects stay as
guarded proxies.
"""

from __future__ import annotations

import dataclasses
import datetime
import enum
import functools
import inspect
from collections.abc import Mapping
from typing import Any, Callable, Iterable

try:
    import lupa

    LUPA_TYPE_OF = lupa.lua_type
except ImportError:
    LUPA_TYPE_OF = None


class LuaSandboxAccessDenied(AttributeError):
    """Raised when procedure code reads or writes something it is not handed."""


class EveryPublicAttributeName(frozenset):
    """Allow-list for namespace objects that resolve any public name dynamically."""

    def __contains__(self, attribute_name: object) -> bool:
        return isinstance(attribute_name, str) and not attribute_name.startswith("_")

    def __and__(self, other: object) -> frozenset:
        return frozenset(name for name in other if name in self)

    def __rand__(self, other: object) -> frozenset:
        return self.__and__(other)


RUNTIME_OBJECT_READABLE_ATTRIBUTE_NAMES: dict[str, frozenset[str]] = {
    "tactus.primitives.control.IterationsPrimitive": frozenset(
        {"current", "exceeded", "increment", "reset"}
    ),
    "tactus.primitives.control.StopPrimitive": frozenset(
        {"requested", "reason", "success", "request", "reset"}
    ),
    "tactus.primitives.file.FilePrimitive": frozenset({"read", "write", "exists", "size"}),
    "tactus.primitives.host.HostPrimitive": frozenset({"call"}),
    "tactus.primitives.human.HumanPrimitive": frozenset(
        {
            "approve",
            "input",
            "review",
            "notify",
            "escalate",
            "select",
            "upload",
            "inputs",
            "multiple",
            "custom",
        }
    ),
    "tactus.primitives.json.JsonPrimitive": frozenset({"encode", "decode"}),
    "tactus.primitives.log.LogPrimitive": frozenset({"debug", "info", "warn", "warning", "error"}),
    "tactus.primitives.message_history.MessageHistoryPrimitive": frozenset(
        {
            "append",
            "inject_system",
            "clear",
            "get",
            "replace",
            "reset",
            "head",
            "tail",
            "slice",
            "tail_tokens",
            "keep_head",
            "keep_tail",
            "keep_tail_tokens",
            "rewind",
            "rewind_to",
            "checkpoint",
            "load_from_node",
            "save_to_node",
        }
    ),
    "tactus.primitives.session.SessionPrimitive": frozenset(
        {"append", "inject_system", "clear", "history", "load_from_node", "save_to_node"}
    ),
    "tactus.primitives.model.ModelPrimitive": frozenset(
        {"predict", "total_cost", "prediction_count", "avg_latency_ms"}
    ),
    "tactus.primitives.procedure.ProcedurePrimitive": frozenset(
        {
            "run",
            "await_children",
            "defer",
            "spawn",
            "status",
            "wait",
            "inject",
            "cancel",
            "wait_any",
            "wait_all",
            "is_complete",
            "all_complete",
        }
    ),
    "tactus.primitives.procedure.ProcedureHandle": frozenset(
        {
            "procedure_id",
            "name",
            "status",
            "result",
            "error",
            "started_at",
            "completed_at",
            "to_dict",
        }
    ),
    "tactus.primitives.retry.RetryPrimitive": frozenset({"with_backoff"}),
    "tactus.primitives.state.StatePrimitive": frozenset(
        {"get", "set", "increment", "append", "all", "clear"}
    ),
    "tactus.primitives.step.CheckpointPrimitive": frozenset(
        {"clear_all", "clear_after", "next_position", "exists", "get"}
    ),
    "tactus.primitives.step.StepPrimitive": frozenset({"checkpoint"}),
    "tactus.primitives.system.SystemPrimitive": frozenset({"alert"}),
    "tactus.primitives.tool.ToolCall": frozenset({"name", "args", "result", "to_dict"}),
    "tactus.primitives.tool.ToolPrimitive": frozenset(
        {"get", "called", "last_result", "last_call", "get_all_calls", "get_call_count"}
    ),
    "tactus.primitives.tool_handle.ToolHandle": frozenset(
        {"name", "call", "called", "last_call", "last_result", "call_count", "reset"}
    ),
    "tactus.primitives.toolset.ToolsetPrimitive": frozenset({"define", "get", "combine", "filter"}),
    "tactus.primitives.handles.ModelHandle": frozenset({"predict"}),
    "tactus.primitives.handles.AgentHandle": frozenset(
        {"output", "usage", "cost", "history", "get_history", "clear_history"}
    ),
    "tactus.dspy.agent.DSPyAgentHandle": frozenset(
        {"name", "output", "usage", "cost", "history", "get_history", "clear_history"}
    ),
    "tactus.protocols.result.TactusResult": frozenset({"output", "usage", "cost_stats", "cost"}),
    "tactus.protocols.cost.UsageStats": frozenset(
        {"prompt_tokens", "completion_tokens", "total_tokens"}
    ),
    "tactus.protocols.cost.CostStats": frozenset(
        {
            "total_cost",
            "prompt_cost",
            "completion_cost",
            "model",
            "provider",
        }
    ),
    "tactus.models.types.PredictionResult": frozenset(
        {"output", "cost", "model_version", "backend_type", "metadata", "get"}
    ),
    "tactus.testing.mock_agent.MockAgentResult": frozenset(
        {
            "message",
            "response",
            "output",
            "tool_calls",
            "data",
            "usage",
            "cost",
            "tokens",
            "new_messages",
        }
    ),
    "tactus.testing.mock_agent.MockAgentPrimitive": frozenset({"turn"}),
    "tactus.models.types.PredictionCost": frozenset(
        {"inference_cost", "compute_time_ms", "tokens_in", "tokens_out"}
    ),
}

CALLABLE_OPAQUE_RUNTIME_CLASS_PATHS: frozenset[str] = frozenset(
    {
        "tactus.primitives.handles.AgentLookup",
        "tactus.primitives.handles.ModelLookup",
        "tactus.primitives.handles.CompactorHandle",
        "tactus.primitives.handles.ContextHandle",
        "tactus.primitives.handles.CorpusHandle",
        "tactus.primitives.handles.RetrieverHandle",
        "tactus.primitives.procedure_callable.ProcedureCallable",
    }
)

MAXIMUM_CONVERSION_DEPTH = 64


def qualified_class_path(python_class: type) -> str:
    return f"{python_class.__module__}.{python_class.__qualname__}"


@functools.lru_cache(maxsize=4096)
def readable_attribute_names_for_class(python_class: type) -> frozenset[str] | None:
    for ancestor_class in python_class.__mro__:
        if isinstance(
            vars(ancestor_class).get("lua_readable_attribute_names"), EveryPublicAttributeName
        ):
            return vars(ancestor_class)["lua_readable_attribute_names"]
    collected_names: set[str] = set()
    class_is_registered = False
    for ancestor_class in python_class.__mro__:
        registered_names = RUNTIME_OBJECT_READABLE_ATTRIBUTE_NAMES.get(
            qualified_class_path(ancestor_class)
        )
        if registered_names is not None:
            class_is_registered = True
            collected_names.update(registered_names)
        declared_names = vars(ancestor_class).get("lua_readable_attribute_names")
        if declared_names is not None:
            class_is_registered = True
            collected_names.update(declared_names)
        if qualified_class_path(ancestor_class) in CALLABLE_OPAQUE_RUNTIME_CLASS_PATHS:
            class_is_registered = True
    if not class_is_registered:
        return None
    return frozenset(collected_names)


def is_lua_value(value: Any) -> bool:
    return LUPA_TYPE_OF is not None and LUPA_TYPE_OF(value) is not None


def is_plain_scalar(value: Any) -> bool:
    return value is None or isinstance(value, (bool, int, float, str, bytes))


def describe_python_type(value: Any) -> str:
    return type(value).__name__


class LuaBoundaryCallable:
    """A Python callable handed to Lua whose results are converted to plain data."""

    __slots__ = ("wrapped_python_callable", "object_boundary")

    def __init__(self, wrapped_python_callable: Callable, object_boundary: "LuaObjectBoundary"):
        self.wrapped_python_callable = wrapped_python_callable
        self.object_boundary = object_boundary

    def __call__(self, *arguments: Any) -> Any:
        bound_receiver = getattr(self.wrapped_python_callable, "__self__", None)
        if arguments and bound_receiver is not None and arguments[0] is bound_receiver:
            arguments = arguments[1:]
        returned_value = self.wrapped_python_callable(*arguments)
        if isinstance(returned_value, tuple):
            return tuple(
                self.object_boundary.convert_python_value_for_lua(element)
                for element in returned_value
            )
        return self.object_boundary.convert_python_value_for_lua(returned_value)

    def __repr__(self) -> str:
        callable_name = getattr(self.wrapped_python_callable, "__name__", "callable")
        return f"<tactus function {callable_name}>"


class LuaObjectBoundary:
    """Attribute handlers and value conversion for one Lua runtime."""

    def __init__(self) -> None:
        self.lua_runtime: Any = None

    def attach_lua_runtime(self, lua_runtime: Any) -> None:
        self.lua_runtime = lua_runtime

    def read_attribute_for_lua(self, python_object: Any, key: Any) -> Any:
        if isinstance(python_object, LuaBoundaryCallable):
            raise LuaSandboxAccessDenied(
                f"Sandbox: procedure code cannot read '{key}' on a function"
            )

        readable_names = readable_attribute_names_for_class(type(python_object))
        if readable_names is not None:
            return self.read_allow_listed_attribute(python_object, key, readable_names)

        if isinstance(python_object, dict):
            return self.convert_python_value_for_lua(python_object.get(key))

        if isinstance(python_object, (list, tuple)):
            if isinstance(key, int) and not isinstance(key, bool):
                if 1 <= key <= len(python_object):
                    return self.convert_python_value_for_lua(python_object[key - 1])
                return None
            raise LuaSandboxAccessDenied(
                f"Sandbox: a Python {describe_python_type(python_object)} can only be "
                f"indexed by number from procedure code"
            )

        raise LuaSandboxAccessDenied(
            f"Sandbox: procedure code cannot read '{key}' on a "
            f"{describe_python_type(python_object)} object"
        )

    def read_allow_listed_attribute(
        self, python_object: Any, key: Any, readable_names: frozenset[str]
    ) -> Any:
        if not isinstance(key, str) or key not in readable_names:
            raise LuaSandboxAccessDenied(
                f"Sandbox: '{key}' is not available on "
                f"{describe_python_type(python_object)} to procedure code"
            )
        try:
            attribute_value = getattr(python_object, key)
        except AttributeError:
            if hasattr(type(python_object), "__getitem__"):
                attribute_value = python_object[key]
            else:
                raise
        return self.convert_python_value_for_lua(attribute_value)

    def write_attribute_for_lua(self, python_object: Any, key: Any, value: Any) -> None:
        raise LuaSandboxAccessDenied(
            f"Sandbox: procedure code cannot modify '{key}' on a "
            f"{describe_python_type(python_object)} object"
        )

    def attribute_handlers(self) -> tuple[Callable, Callable]:
        return (self.read_attribute_for_lua, self.write_attribute_for_lua)

    def convert_python_value_for_lua(self, value: Any) -> Any:
        return self.convert_python_value_for_lua_at_depth(value, 0)

    def convert_python_value_for_lua_at_depth(self, value: Any, depth: int) -> Any:
        if depth > MAXIMUM_CONVERSION_DEPTH:
            raise LuaSandboxAccessDenied(
                "Sandbox: a value handed to procedure code is nested too deeply to convert"
            )
        if is_plain_scalar(value) or is_lua_value(value):
            return value
        if isinstance(value, LuaBoundaryCallable):
            return value
        if readable_attribute_names_for_class(type(value)) is not None:
            return value
        if isinstance(value, Mapping):
            return self.lua_table_from_pairs(value.items(), depth)
        if isinstance(value, (list, tuple, set, frozenset)):
            return self.lua_table_from_sequence(value, depth)
        if isinstance(value, enum.Enum):
            return self.convert_python_value_for_lua_at_depth(value.value, depth + 1)
        if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
            return value.isoformat()
        if dataclasses.is_dataclass(value) and not isinstance(value, type):
            return self.lua_table_from_pairs(
                (
                    (field_definition.name, getattr(value, field_definition.name))
                    for field_definition in dataclasses.fields(value)
                    if not field_definition.name.startswith("_")
                ),
                depth,
            )
        if is_pydantic_model_instance(value):
            return self.lua_table_from_pairs(
                (
                    (field_name, getattr(value, field_name))
                    for field_name in type(value).model_fields
                    if not field_name.startswith("_")
                ),
                depth,
            )
        if callable(value) and not inspect.isclass(value):
            return LuaBoundaryCallable(value, self)
        return value

    def lua_table_from_pairs(self, key_value_pairs: Iterable[tuple[Any, Any]], depth: int) -> Any:
        lua_table = self.lua_runtime.table()
        for key, element in key_value_pairs:
            if not isinstance(key, (str, int, float, bool)):
                key = str(key)
            lua_table[key] = self.convert_python_value_for_lua_at_depth(element, depth + 1)
        return lua_table

    def lua_table_from_sequence(self, sequence: Iterable[Any], depth: int) -> Any:
        lua_table = self.lua_runtime.table()
        for one_based_index, element in enumerate(sequence, 1):
            lua_table[one_based_index] = self.convert_python_value_for_lua_at_depth(
                element, depth + 1
            )
        return lua_table


def is_pydantic_model_instance(value: Any) -> bool:
    model_fields = getattr(type(value), "model_fields", None)
    return isinstance(model_fields, dict) and hasattr(value, "model_dump")
