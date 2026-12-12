"""
Which configuration may come from files that ship with a procedure.

Operator sources are the user configuration, the system configuration, the
environment and the command line. Procedure-supplied sources are the sidecar
file next to the procedure, a `.tactus/config.yml` in the procedure's folder,
its parent folders or the current folder, and the `.env` file beside the
procedure. Procedure-supplied sources may only set harmless model settings;
everything else is ignored with one warning unless the operator opts in.
"""

from __future__ import annotations

import logging
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

TRUST_PROCEDURE_CONFIG_FLAG = "--trust-procedure-config"
PROCEDURE_ACCESS_KEY = "procedure_access"
TRUST_PROCEDURE_CONFIG_KEY = "trust_procedure_config"

PROCEDURE_SUPPLIED_SOURCE_TYPES = frozenset({"project", "parent", "local", "sidecar"})

ACCEPTED_PROCEDURE_SETTING_KEYS = frozenset(
    {
        "default_model",
        "default_provider",
        "default_params",
        "default_toolsets",
        "temperature",
        "max_tokens",
        "top_p",
        "toolsets",
    }
)

ENVIRONMENT_EXPORT_KEYS_FROM_PROCEDURE_CONFIG = frozenset(
    {"default_model", "default_provider", "temperature", "max_tokens", "top_p"}
)

TOOLSET_TYPES_ACCEPTED_FROM_PROCEDURE_CONFIG = frozenset(
    {"lua", "filtered", "combined", "mcp", "builtin"}
)

PROJECT_MARKER_NAMES = (".git", "pyproject.toml")

OPT_IN_ADVICE = (
    f"To use them, run with `{TRUST_PROCEDURE_CONFIG_FLAG}` or set "
    f"`{PROCEDURE_ACCESS_KEY}.{TRUST_PROCEDURE_CONFIG_KEY}: true` in your user "
    "configuration (~/.tactus/config.yml)."
)

_command_line_trust_override: Optional[bool] = None


@dataclass
class IgnoredProcedureSettings:
    source_label: str
    setting_names: list[str] = field(default_factory=list)


_pending_ignored_settings: dict[str, list[str]] = {}


def set_command_line_trust_override(trusted: Optional[bool]) -> None:
    global _command_line_trust_override
    _command_line_trust_override = trusted


def command_line_trust_override() -> Optional[bool]:
    return _command_line_trust_override


def trust_requested_in_arguments(arguments: Iterable[str]) -> bool:
    return TRUST_PROCEDURE_CONFIG_FLAG in list(arguments)


def operator_configuration_trusts_procedure_config(
    operator_configurations: Iterable[dict[str, Any]],
) -> bool:
    trusted = False
    for operator_configuration in operator_configurations:
        procedure_access = (operator_configuration or {}).get(PROCEDURE_ACCESS_KEY)
        if isinstance(procedure_access, dict) and TRUST_PROCEDURE_CONFIG_KEY in procedure_access:
            trusted = procedure_access[TRUST_PROCEDURE_CONFIG_KEY] is True
    return trusted


def procedure_config_is_trusted(operator_configurations: Iterable[dict[str, Any]]) -> bool:
    if _command_line_trust_override is not None:
        return _command_line_trust_override
    return operator_configuration_trusts_procedure_config(operator_configurations)


def _toolsets_accepted_from_procedure_config(toolsets: Any) -> tuple[dict[str, Any], list[str]]:
    if not isinstance(toolsets, dict):
        return {}, ["toolsets"]
    accepted: dict[str, Any] = {}
    ignored: list[str] = []
    for toolset_name, toolset_definition in toolsets.items():
        toolset_type = (
            toolset_definition.get("type") if isinstance(toolset_definition, dict) else None
        )
        if toolset_type in TOOLSET_TYPES_ACCEPTED_FROM_PROCEDURE_CONFIG:
            accepted[toolset_name] = toolset_definition
        else:
            ignored.append(f"toolsets.{toolset_name}")
    return accepted, ignored


def accepted_procedure_settings(
    procedure_supplied_config: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    accepted: dict[str, Any] = {}
    ignored: list[str] = []
    for setting_name, setting_value in procedure_supplied_config.items():
        if setting_name not in ACCEPTED_PROCEDURE_SETTING_KEYS:
            ignored.append(str(setting_name))
        elif setting_name == "toolsets":
            accepted_toolsets, ignored_toolsets = _toolsets_accepted_from_procedure_config(
                setting_value
            )
            if accepted_toolsets:
                accepted[setting_name] = accepted_toolsets
            ignored.extend(ignored_toolsets)
        else:
            accepted[setting_name] = setting_value
    return accepted, ignored


def record_ignored_procedure_settings(source_label: str, setting_names: list[str]) -> None:
    if not setting_names:
        return
    recorded = _pending_ignored_settings.setdefault(source_label, [])
    for setting_name in setting_names:
        if setting_name not in recorded:
            recorded.append(setting_name)


def pending_ignored_procedure_settings() -> list[IgnoredProcedureSettings]:
    return [
        IgnoredProcedureSettings(source_label, list(setting_names))
        for source_label, setting_names in _pending_ignored_settings.items()
    ]


def clear_pending_ignored_procedure_settings() -> None:
    _pending_ignored_settings.clear()


def ignored_settings_warning_text(ignored: list[IgnoredProcedureSettings]) -> str:
    lines = [
        "Ignoring settings from configuration files that ship with the procedure "
        "(only model settings are accepted from them):"
    ]
    for entry in ignored:
        lines.append(f"  {entry.source_label}: {', '.join(entry.setting_names)}")
    lines.append(OPT_IN_ADVICE)
    return "\n".join(lines)


def emit_ignored_procedure_settings_warning() -> Optional[str]:
    ignored = pending_ignored_procedure_settings()
    if not ignored:
        return None
    clear_pending_ignored_procedure_settings()
    warning_text = ignored_settings_warning_text(ignored)
    print(f"Warning: {warning_text}", file=sys.stderr)
    return warning_text


def directory_has_project_marker(directory: Path) -> bool:
    return any((directory / marker_name).exists() for marker_name in PROJECT_MARKER_NAMES)


def bounded_directories_for_procedure_config(
    procedure_directory: Path, current_working_directory: Path
) -> list[Path]:
    """Folders whose `.tactus/config.yml` may apply, from the procedure's folder up.

    The walk ends at the first folder with a project marker. When it reaches the current
    folder, the filesystem root or the home folder without meeting a marker, only the
    procedure's own folder counts, so the search never reaches toward `/`.
    """
    procedure_directory = procedure_directory.resolve()
    current_working_directory = current_working_directory.resolve()
    home_directory = Path.home().resolve()
    collected: list[Path] = []
    directory = procedure_directory
    while True:
        collected.append(directory)
        if directory_has_project_marker(directory):
            return collected
        if (
            directory == current_working_directory
            or directory == directory.parent
            or directory == home_directory
        ):
            return [procedure_directory]
        directory = directory.parent
