"""
Where an operator policy may come from.

Only places the procedure's author does not control are read: the command
line, the Python API, and user or system configuration. Configuration that can
ship with a procedure (sidecar, directory and project files) is never read for
operator policy, so a procedure cannot bring its own operator policy or clear
the operator's.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

OPERATOR_POLICY_CONFIGURATION_KEY = "operator_policy"


def operator_policy_source_label(operator_policy_path: Path) -> str:
    return f"operator policy {operator_policy_path}"


def read_operator_policy_file(operator_policy_path: Path) -> str:
    return Path(operator_policy_path).read_text(encoding="utf-8")


def operator_policy_path_named_in_configuration_file(configuration_path: Path) -> Optional[Path]:
    from tactus.core.config_manager import ConfigManager

    configuration = ConfigManager()._load_yaml_file(configuration_path) or {}
    named_operator_policy = configuration.get(OPERATOR_POLICY_CONFIGURATION_KEY)
    if not named_operator_policy:
        return None
    operator_policy_path = Path(str(named_operator_policy)).expanduser()
    if not operator_policy_path.is_absolute():
        operator_policy_path = configuration_path.parent / operator_policy_path
    return operator_policy_path


def operator_policy_configuration_paths_most_specific_first() -> list[Path]:
    from tactus.core.config_manager import ConfigManager

    configuration_manager = ConfigManager()
    user_configuration_paths = list(reversed(configuration_manager._get_user_config_paths()))
    system_configuration_paths = list(configuration_manager._get_system_config_paths())
    return user_configuration_paths + system_configuration_paths


def operator_policy_file_from_configuration() -> Optional[Path]:
    for configuration_path in operator_policy_configuration_paths_most_specific_first():
        if not configuration_path.exists():
            continue
        operator_policy_path = operator_policy_path_named_in_configuration_file(configuration_path)
        if operator_policy_path is not None:
            return operator_policy_path
    return None


def procedure_configuration_paths(procedure_path: Path) -> list[Path]:
    from tactus.core.config_manager import ConfigManager

    configuration_manager = ConfigManager()
    candidate_paths: list[Path] = [Path.cwd() / ".tactus" / "config.yml"]
    procedure_directory = Path(procedure_path).parent.resolve()
    candidate_paths.extend(configuration_manager._find_directory_configs(procedure_directory))
    candidate_paths.append(procedure_directory / ".tactus" / "config.yml")
    sidecar_path = configuration_manager._find_sidecar_config(Path(procedure_path))
    if sidecar_path is not None:
        candidate_paths.append(sidecar_path)
    trusted_paths = {
        trusted_path.resolve()
        for trusted_path in operator_policy_configuration_paths_most_specific_first()
    }
    unique_paths: list[Path] = []
    for candidate_path in candidate_paths:
        if not candidate_path.exists():
            continue
        resolved_path = candidate_path.resolve()
        if resolved_path in trusted_paths or resolved_path in unique_paths:
            continue
        unique_paths.append(resolved_path)
    return unique_paths


def ignored_operator_policy_warnings(procedure_path: Path) -> list[str]:
    from tactus.core.config_manager import ConfigManager

    configuration_manager = ConfigManager()
    warnings = []
    for configuration_path in procedure_configuration_paths(procedure_path):
        configuration: Any = configuration_manager._load_yaml_file(configuration_path) or {}
        if isinstance(configuration, dict) and OPERATOR_POLICY_CONFIGURATION_KEY in configuration:
            warnings.append(
                f"Ignoring {OPERATOR_POLICY_CONFIGURATION_KEY} in {configuration_path}: an operator "
                "policy is read only from the command line, the Python API, or user or system "
                "configuration."
            )
    return warnings


def warn_about_ignored_operator_policy_configuration(procedure_path: Path) -> list[str]:
    warnings = ignored_operator_policy_warnings(procedure_path)
    for warning in warnings:
        logger.warning("[POLICY] %s", warning)
    return warnings


def operator_policy_file_for_command_line_run(
    procedure_path: Path, operator_policy_file_from_flag: Optional[Path]
) -> Optional[Path]:
    warn_about_ignored_operator_policy_configuration(procedure_path)
    if operator_policy_file_from_flag is not None:
        return Path(operator_policy_file_from_flag).expanduser().absolute()
    return operator_policy_file_from_configuration()
