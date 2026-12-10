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
import os
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

OPERATOR_POLICY_CONFIGURATION_KEY = "operator_policy"


def operator_policy_source_label(operator_policy_path: Path) -> str:
    return f"operator policy {operator_policy_path}"


def read_operator_policy_file(operator_policy_path: Path) -> str:
    return Path(operator_policy_path).read_text(encoding="utf-8")


def configuration_file_contents(configuration_path: Path) -> dict[str, Any]:
    import yaml

    try:
        configuration = yaml.safe_load(Path(configuration_path).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        logger.warning("[POLICY] Could not read configuration %s", configuration_path)
        return {}
    return configuration if isinstance(configuration, dict) else {}


def operator_policy_path_named_in_configuration_file(configuration_path: Path) -> Optional[Path]:
    named_operator_policy = configuration_file_contents(configuration_path).get(
        OPERATOR_POLICY_CONFIGURATION_KEY
    )
    if not named_operator_policy:
        return None
    operator_policy_path = Path(str(named_operator_policy)).expanduser()
    if not operator_policy_path.is_absolute():
        operator_policy_path = configuration_path.parent / operator_policy_path
    return operator_policy_path


def user_configuration_paths_most_specific_first() -> list[Path]:
    xdg_configuration_home = os.environ.get("XDG_CONFIG_HOME")
    xdg_configuration_path = (
        Path(xdg_configuration_home) / "tactus" / "config.yml"
        if xdg_configuration_home
        else Path.home() / ".config" / "tactus" / "config.yml"
    )
    return [Path.home() / ".tactus" / "config.yml", xdg_configuration_path]


def system_configuration_paths_most_specific_first() -> list[Path]:
    if os.name == "nt":
        program_data = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
        return [program_data / "tactus" / "config.yml"]
    return [Path("/usr/local/etc/tactus/config.yml"), Path("/etc/tactus/config.yml")]


def operator_policy_configuration_paths_most_specific_first() -> list[Path]:
    return (
        user_configuration_paths_most_specific_first()
        + system_configuration_paths_most_specific_first()
    )


def operator_policy_file_from_configuration() -> Optional[Path]:
    for configuration_path in operator_policy_configuration_paths_most_specific_first():
        if not configuration_path.exists():
            continue
        operator_policy_path = operator_policy_path_named_in_configuration_file(configuration_path)
        if operator_policy_path is not None:
            return operator_policy_path
    return None


def sidecar_configuration_paths(procedure_path: Path) -> list[Path]:
    procedure_path = Path(procedure_path)
    candidate_paths = [procedure_path.parent / f"{procedure_path.name}.yml"]
    if procedure_path.suffix == ".tac":
        candidate_paths.append(procedure_path.with_suffix(".yml"))
    return candidate_paths


def directory_configuration_paths(procedure_path: Path) -> list[Path]:
    candidate_paths = [Path.cwd() / ".tactus" / "config.yml"]
    directory = Path(procedure_path).parent.resolve()
    while True:
        candidate_paths.append(directory / ".tactus" / "config.yml")
        if directory == directory.parent:
            break
        directory = directory.parent
    return candidate_paths


def procedure_configuration_paths(procedure_path: Path) -> list[Path]:
    trusted_paths = {
        trusted_path.resolve()
        for trusted_path in operator_policy_configuration_paths_most_specific_first()
    }
    unique_paths: list[Path] = []
    for candidate_path in directory_configuration_paths(
        procedure_path
    ) + sidecar_configuration_paths(procedure_path):
        if not candidate_path.is_file():
            continue
        resolved_path = candidate_path.resolve()
        if resolved_path in trusted_paths or resolved_path in unique_paths:
            continue
        unique_paths.append(resolved_path)
    return unique_paths


def ignored_operator_policy_warnings(procedure_path: Path) -> list[str]:
    return [
        f"Ignoring {OPERATOR_POLICY_CONFIGURATION_KEY} in {configuration_path}: an operator "
        "policy is read only from the command line, the Python API, or user or system "
        "configuration."
        for configuration_path in procedure_configuration_paths(procedure_path)
        if OPERATOR_POLICY_CONFIGURATION_KEY in configuration_file_contents(configuration_path)
    ]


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


HOSTED_OPERATOR_POLICY_ENVIRONMENT_VARIABLE = "TACTUS_OPERATOR_POLICY_PATH"


class HostedOperatorPolicyError(RuntimeError):
    pass


def hosted_operator_policy_file(
    environment: Any, base_directory: Optional[Path] = None
) -> Optional[Path]:
    """The operator policy a hosted runtime (Lambda, AgentCore) was deployed with, if any.

    TACTUS_OPERATOR_POLICY_PATH names a policy file packaged with the code. A relative path
    resolves against LAMBDA_TASK_ROOT, then base_directory, then the working directory. A set
    variable that names no file is an error, so a misconfigured host never runs without the
    policy its operator meant it to have.
    """
    configured_path = environment.get(HOSTED_OPERATOR_POLICY_ENVIRONMENT_VARIABLE)
    if not configured_path:
        return None
    candidate_path = Path(configured_path)
    if not candidate_path.is_absolute():
        root = environment.get("LAMBDA_TASK_ROOT") or base_directory or Path(os.getcwd())
        candidate_path = Path(root) / candidate_path
    if not candidate_path.is_file():
        raise HostedOperatorPolicyError(
            f"{HOSTED_OPERATOR_POLICY_ENVIRONMENT_VARIABLE} points to {candidate_path}, "
            "which is not a file."
        )
    return candidate_path


def with_hosted_operator_policy(
    runtime_options: Optional[dict], environment: Any, base_directory: Optional[Path] = None
) -> dict:
    """runtime_options plus operator_policy_file when the host was given one."""
    merged_options = dict(runtime_options or {})
    policy_file = hosted_operator_policy_file(environment, base_directory)
    if policy_file is not None:
        merged_options.setdefault("operator_policy_file", str(policy_file))
    return merged_options
