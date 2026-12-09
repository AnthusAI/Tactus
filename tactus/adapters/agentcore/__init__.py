"""Optional adapter for Amazon Bedrock AgentCore.

Requires the aws extra. Nothing in core Tactus imports this package.
"""

try:
    import boto3  # noqa: F401
except ImportError as import_error:
    raise ImportError(
        "tactus.adapters.agentcore requires boto3. "
        'Install it with: pip install "tactus[agentcore]"'
    ) from import_error

from tactus.adapters.agentcore.memory_storage import (
    AGENTCORE_JSON_PAYLOAD_LIMIT_BYTES,
    AgentCoreMemoryStorage,
    AgentCoreMemoryStorageError,
)

__all__ = [
    "AGENTCORE_JSON_PAYLOAD_LIMIT_BYTES",
    "AgentCoreMemoryStorage",
    "AgentCoreMemoryStorageError",
]
