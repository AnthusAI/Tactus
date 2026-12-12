"""
What procedure code may reach on the machine it runs on, as set by the operator.

Procedure code reads and writes files only inside the procedure's folder, and
reads no environment variables, unless the operator widens that. Only places the
procedure's author does not control are read: arguments of the runtime, the
command line, user and system configuration, and the operator's own environment.
Configuration that can ship with a procedure (sidecar and project files) is
never read for this.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional, Union

logger = logging.getLogger(__name__)

PROCEDURE_ACCESS_CONFIGURATION_KEY = "procedure_access"
FILE_DIRECTORIES_CONFIGURATION_KEY = "file_directories"
ENVIRONMENT_VARIABLES_CONFIGURATION_KEY = "environment_variables"
REQUIRE_COMMAND_PERMIT_CONFIGURATION_KEY = "require_command_permit"
REQUIRE_COMMAND_PERMIT_ENVIRONMENT_VARIABLE = "TACTUS_REQUIRE_COMMAND_PERMIT"
ALLOWED_FILE_DIRECTORIES_ENVIRONMENT_VARIABLE = "TACTUS_ALLOW_FILE_DIRECTORIES"
ALLOWED_ENVIRONMENT_VARIABLES_ENVIRONMENT_VARIABLE = "TACTUS_ALLOW_ENVIRONMENT_VARIABLES"
ENVIRONMENT_VARIABLES_EVERY_PROCEDURE_MAY_READ = frozenset({"TACTUS_MOCK_MODE"})
DIRECTORY_NAMES_THE_RUNTIME_OWNS = frozenset({".tactus", ".tac"})
FILE_NAME_ENDINGS_THE_RUNTIME_OWNS = (".policy-events.jsonl",)

FILE_OUTSIDE_ALLOWED_DIRECTORIES_ADVICE = (
    "Procedure code reads and writes files only inside the procedure's folder. "
    "To allow another folder, the operator names it with `tactus run --allow-files <folder>`, "
    f"with `{PROCEDURE_ACCESS_CONFIGURATION_KEY}.{FILE_DIRECTORIES_CONFIGURATION_KEY}` in the "
    "user configuration (~/.tactus/config.yml), or with the "
    f"{ALLOWED_FILE_DIRECTORIES_ENVIRONMENT_VARIABLE} environment variable."
)
ENVIRONMENT_VARIABLE_NOT_ALLOWED_ADVICE = (
    "Procedure code reads only the environment variables the operator allows. "
    "To allow one, the operator names it with `tactus run --allow-env <NAME>`, "
    f"with `{PROCEDURE_ACCESS_CONFIGURATION_KEY}.{ENVIRONMENT_VARIABLES_CONFIGURATION_KEY}` in "
    "the user configuration (~/.tactus/config.yml), or with the "
    f"{ALLOWED_ENVIRONMENT_VARIABLES_ENVIRONMENT_VARIABLE} environment variable."
)


class FileOutsideAllowedDirectoriesError(PermissionError):
    def __init__(self, requested_path: str):
        super().__init__(
            f"File access refused: {requested_path} is outside the procedure's folder. "
            + FILE_OUTSIDE_ALLOWED_DIRECTORIES_ADVICE
        )


class RuntimeOwnedFileError(PermissionError):
    def __init__(self, requested_path: str):
        super().__init__(
            f"File access refused: {requested_path} belongs to the Tactus runtime "
            "(its configuration, saved state or the operator's policy), "
            "and procedure code may not read or write it."
        )


def resolved_path_is_inside(resolved_path: str, resolved_directory: str) -> bool:
    return resolved_path == resolved_directory or resolved_path.startswith(
        resolved_directory.rstrip(os.sep) + os.sep
    )


@dataclass(frozen=True)
class ProcedureCodeAccess:
    allowed_file_directories: tuple[str, ...] = ()
    allowed_environment_variables: frozenset[str] = frozenset()
    runtime_owned_paths: tuple[str, ...] = ()
    environment_variables_already_reported: set = field(default_factory=set, compare=False)

    def refuse_runtime_owned_path(
        self, requested_path: str, resolved_path: str, containing_directory: str
    ) -> None:
        path_below_containing_directory = os.path.relpath(resolved_path, containing_directory)
        path_belongs_to_the_runtime = (
            resolved_path.endswith(FILE_NAME_ENDINGS_THE_RUNTIME_OWNS)
            or any(
                path_component in DIRECTORY_NAMES_THE_RUNTIME_OWNS
                for path_component in Path(path_below_containing_directory).parts
            )
            or any(
                resolved_path_is_inside(resolved_path, runtime_owned_path)
                for runtime_owned_path in self.runtime_owned_paths
            )
        )
        if path_belongs_to_the_runtime:
            raise RuntimeOwnedFileError(requested_path)

    def resolved_file_path(
        self,
        requested_path: str,
        base_directory: Union[str, Path],
        *,
        operator_allowed_directories_apply: bool = True,
    ) -> Path:
        resolved_base_directory = os.path.realpath(str(base_directory))
        resolved_path = os.path.realpath(os.path.join(resolved_base_directory, str(requested_path)))
        directories_procedure_code_may_use = (resolved_base_directory,) + (
            self.allowed_file_directories if operator_allowed_directories_apply else ()
        )
        for allowed_directory in directories_procedure_code_may_use:
            if resolved_path_is_inside(resolved_path, allowed_directory):
                self.refuse_runtime_owned_path(
                    str(requested_path), resolved_path, allowed_directory
                )
                return Path(resolved_path)
        raise FileOutsideAllowedDirectoriesError(str(requested_path))

    def environment_variable_value(self, variable_name: Any) -> Optional[str]:
        variable_name = str(variable_name)
        if (
            variable_name in ENVIRONMENT_VARIABLES_EVERY_PROCEDURE_MAY_READ
            or variable_name in self.allowed_environment_variables
        ):
            return os.environ.get(variable_name)
        if variable_name not in self.environment_variables_already_reported:
            self.environment_variables_already_reported.add(variable_name)
            logger.warning(
                "os.getenv(%r) returned nil: the operator has not allowed this variable. %s",
                variable_name,
                ENVIRONMENT_VARIABLE_NOT_ALLOWED_ADVICE,
            )
        return None


def names_listed_in(configured_value: Any) -> list[str]:
    if configured_value is None:
        return []
    if isinstance(configured_value, str):
        return [configured_value]
    if isinstance(configured_value, (list, tuple, set, frozenset)):
        return [str(listed_name) for listed_name in configured_value if str(listed_name).strip()]
    return []


def procedure_access_named_in_operator_configuration() -> tuple[list[str], list[str]]:
    from tactus.policy.operator_policy_sources import (
        configuration_file_contents,
        operator_policy_configuration_paths_most_specific_first,
    )

    file_directories: list[str] = []
    environment_variables: list[str] = []
    for configuration_path in operator_policy_configuration_paths_most_specific_first():
        if not configuration_path.is_file():
            continue
        procedure_access_settings = configuration_file_contents(configuration_path).get(
            PROCEDURE_ACCESS_CONFIGURATION_KEY
        )
        if not isinstance(procedure_access_settings, dict):
            continue
        for listed_directory in names_listed_in(
            procedure_access_settings.get(FILE_DIRECTORIES_CONFIGURATION_KEY)
        ):
            directory_path = Path(listed_directory).expanduser()
            if not directory_path.is_absolute():
                directory_path = configuration_path.parent / directory_path
            file_directories.append(str(directory_path))
        environment_variables.extend(
            names_listed_in(procedure_access_settings.get(ENVIRONMENT_VARIABLES_CONFIGURATION_KEY))
        )
    return file_directories, environment_variables


def command_permit_required_by_operator(required_on_command_line: bool = False) -> bool:
    if required_on_command_line:
        return True
    if os.environ.get(REQUIRE_COMMAND_PERMIT_ENVIRONMENT_VARIABLE, "").lower() in (
        "1",
        "true",
        "yes",
    ):
        return True
    from tactus.policy.operator_policy_sources import (
        configuration_file_contents,
        operator_policy_configuration_paths_most_specific_first,
    )

    for configuration_path in operator_policy_configuration_paths_most_specific_first():
        if not configuration_path.is_file():
            continue
        procedure_access_settings = configuration_file_contents(configuration_path).get(
            PROCEDURE_ACCESS_CONFIGURATION_KEY
        )
        if (
            isinstance(procedure_access_settings, dict)
            and procedure_access_settings.get(REQUIRE_COMMAND_PERMIT_CONFIGURATION_KEY) is True
        ):
            return True
    return False


def procedure_access_named_in_operator_environment() -> tuple[list[str], list[str]]:
    file_directories = [
        listed_directory
        for listed_directory in os.environ.get(
            ALLOWED_FILE_DIRECTORIES_ENVIRONMENT_VARIABLE, ""
        ).split(os.pathsep)
        if listed_directory.strip()
    ]
    environment_variables = [
        listed_name.strip()
        for listed_name in os.environ.get(
            ALLOWED_ENVIRONMENT_VARIABLES_ENVIRONMENT_VARIABLE, ""
        ).split(",")
        if listed_name.strip()
    ]
    return file_directories, environment_variables


def procedure_code_access_for_run(
    *,
    allowed_file_directories: Optional[Iterable[Union[str, Path]]] = None,
    allowed_environment_variables: Optional[Iterable[str]] = None,
    runtime_owned_paths: Iterable[Union[str, Path]] = (),
) -> ProcedureCodeAccess:
    configured_directories, configured_variables = (
        procedure_access_named_in_operator_configuration()
    )
    environment_directories, environment_variables = (
        procedure_access_named_in_operator_environment()
    )
    every_allowed_directory = [
        *(str(directory) for directory in (allowed_file_directories or ())),
        *configured_directories,
        *environment_directories,
    ]
    every_allowed_variable = [
        *(str(variable_name) for variable_name in (allowed_environment_variables or ())),
        *configured_variables,
        *environment_variables,
    ]
    return ProcedureCodeAccess(
        allowed_file_directories=tuple(
            dict.fromkeys(
                os.path.realpath(os.path.expanduser(directory))
                for directory in every_allowed_directory
            )
        ),
        allowed_environment_variables=frozenset(every_allowed_variable),
        runtime_owned_paths=tuple(
            dict.fromkeys(
                os.path.realpath(os.path.expanduser(str(runtime_owned_path)))
                for runtime_owned_path in runtime_owned_paths
            )
        ),
    )
