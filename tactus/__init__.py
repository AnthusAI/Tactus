"""
Tactus: Lua-based DSL for agentic workflows.

Tactus provides a declarative workflow engine for AI agents with pluggable
backends for storage, HITL, and chat recording.
"""

__version__ = "0.54.1"

# Core exports
from tactus.core.runtime import TactusRuntime
from tactus.core.exceptions import (
    TactusRuntimeError,
    ProcedureWaitingForChildren,
    ProcedureWaitingForHuman,
    ProcedureWaitingForTime,
    ProcedureConfigError,
    LuaSandboxError,
    OutputValidationError,
)

from tactus.reactive.running_procedure import RunningReactiveProcedure, start

# Protocol exports
from tactus.protocols.storage import StorageBackend, ProcedureMetadata
from tactus.protocols.models import CheckpointEntry, MessageClassification
from tactus.protocols.hitl import HITLHandler, HITLRequest, HITLResponse
from tactus.protocols.chat_recorder import ChatRecorder, ChatMessage
from tactus.protocols.config import TactusConfig, ProcedureConfig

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
