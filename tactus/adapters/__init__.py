"""
Tactus adapters - Built-in implementations of Tactus protocols.
"""


# Legacy HITL handler (maintained for backward compatibility)

# New control loop architecture

import importlib as _importlib
from typing import Any as _Any

_LAZY_EXPORTS = {
    "MemoryStorage": ("tactus.adapters.memory", "MemoryStorage"),
    "FileStorage": ("tactus.adapters.file_storage", "FileStorage"),
    "CLIHITLHandler": ("tactus.adapters.cli_hitl", "CLIHITLHandler"),
    "ControlLoopHandler": ("tactus.adapters.control_loop", "ControlLoopHandler"),
    "load_channels_from_config": ("tactus.adapters.channels", "load_channels_from_config"),
    "load_default_channels": ("tactus.adapters.channels", "load_default_channels"),
    "CLIControlChannel": ("tactus.adapters.channels.cli", "CLIControlChannel"),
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
    "MemoryStorage",
    "FileStorage",
    # Legacy HITL
    "CLIHITLHandler",
    # New control loop
    "ControlLoopHandler",
    "CLIControlChannel",
    "load_channels_from_config",
    "load_default_channels",
]
