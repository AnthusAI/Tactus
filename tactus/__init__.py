"""
Tactus: Lua-based DSL for agentic workflows.

Tactus provides a declarative workflow engine for AI agents with pluggable
backends for storage, HITL, and chat recording.
"""

__version__ = "0.56.0"

import importlib
from typing import Any

_MODULE_BY_EXPORTED_NAME = {
    "TactusRuntime": "tactus.core.runtime",
    "TactusRuntimeError": "tactus.core.exceptions",
    "ProcedureWaitingForChildren": "tactus.core.exceptions",
    "ProcedureWaitingForHuman": "tactus.core.exceptions",
    "ProcedureWaitingForTime": "tactus.core.exceptions",
    "ProcedureConfigError": "tactus.core.exceptions",
    "LuaSandboxError": "tactus.core.exceptions",
    "OutputValidationError": "tactus.core.exceptions",
    "RunningReactiveProcedure": "tactus.reactive.running_procedure",
    "start": "tactus.reactive.running_procedure",
    "StorageBackend": "tactus.protocols.storage",
    "ProcedureMetadata": "tactus.protocols.storage",
    "CheckpointEntry": "tactus.protocols.models",
    "MessageClassification": "tactus.protocols.models",
    "HITLHandler": "tactus.protocols.hitl",
    "HITLRequest": "tactus.protocols.hitl",
    "HITLResponse": "tactus.protocols.hitl",
    "ChatRecorder": "tactus.protocols.chat_recorder",
    "ChatMessage": "tactus.protocols.chat_recorder",
    "TactusConfig": "tactus.protocols.config",
    "ProcedureConfig": "tactus.protocols.config",
}


def __getattr__(exported_name: str) -> Any:
    module_name = _MODULE_BY_EXPORTED_NAME.get(exported_name)
    if module_name is None:
        raise AttributeError(f"module 'tactus' has no attribute {exported_name!r}")
    exported_value = getattr(importlib.import_module(module_name), exported_name)
    globals()[exported_name] = exported_value
    return exported_value


def __dir__() -> list:
    return sorted(set(globals()) | set(_MODULE_BY_EXPORTED_NAME))


__all__ = [
    # Version
    "__version__",
    # Runtime
    "TactusRuntime",
    "RunningReactiveProcedure",
    "start",
    # Exceptions
    "TactusRuntimeError",
    "ProcedureWaitingForChildren",
    "ProcedureWaitingForHuman",
    "ProcedureWaitingForTime",
    "ProcedureConfigError",
    "LuaSandboxError",
    "OutputValidationError",
    # Protocols
    "StorageBackend",
    "ProcedureMetadata",
    "CheckpointEntry",
    "MessageClassification",
    "HITLHandler",
    "HITLRequest",
    "HITLResponse",
    "ChatRecorder",
    "ChatMessage",
    "TactusConfig",
    "ProcedureConfig",
]
