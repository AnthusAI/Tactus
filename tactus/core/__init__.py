"""
Tactus core - Runtime execution engine and core components.
"""

import importlib as _importlib
from typing import Any as _Any

_LAZY_EXPORTS = {
    "TactusRuntime": ("tactus.core.runtime", "TactusRuntime"),
    "ExecutionContext": ("tactus.core.execution_context", "ExecutionContext"),
    "BaseExecutionContext": ("tactus.core.execution_context", "BaseExecutionContext"),
    "InMemoryExecutionContext": ("tactus.core.execution_context", "InMemoryExecutionContext"),
    "LuaSandbox": ("tactus.core.lua_sandbox", "LuaSandbox"),
    "LuaSandboxError": ("tactus.core.lua_sandbox", "LuaSandboxError"),
    "ProcedureYAMLParser": ("tactus.core.yaml_parser", "ProcedureYAMLParser"),
    "ProcedureConfigError": ("tactus.core.yaml_parser", "ProcedureConfigError"),
    "OutputValidator": ("tactus.core.output_validator", "OutputValidator"),
    "OutputValidationError": ("tactus.core.output_validator", "OutputValidationError"),
    "TactusRuntimeError": ("tactus.core.exceptions", "TactusRuntimeError"),
    "ProcedureWaitingForChildren": ("tactus.core.exceptions", "ProcedureWaitingForChildren"),
    "ProcedureWaitingForHuman": ("tactus.core.exceptions", "ProcedureWaitingForHuman"),
    "ProcedureWaitingForTime": ("tactus.core.exceptions", "ProcedureWaitingForTime"),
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
    "TactusRuntime",
    "TactusRuntimeError",
    "ExecutionContext",
    "BaseExecutionContext",
    "InMemoryExecutionContext",
    "LuaSandbox",
    "LuaSandboxError",
    "ProcedureYAMLParser",
    "ProcedureConfigError",
    "OutputValidator",
    "OutputValidationError",
    "ProcedureWaitingForHuman",
    "ProcedureWaitingForChildren",
    "ProcedureWaitingForTime",
]
