"""
Shared validation for identifiers that become storage keys, file names or socket names.

Every storage backend and the control channel use these helpers so that a user supplied
identifier can never address anything outside the place that backend manages.
"""

import os
import re
from pathlib import Path

MAXIMUM_STORAGE_IDENTIFIER_LENGTH = 200
STORAGE_IDENTIFIER_PATTERN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")
UNSAFE_CHARACTER_PATTERN = re.compile(r"[^A-Za-z0-9._-]")
PRIVATE_FILE_MODE = 0o600
PRIVATE_DIRECTORY_MODE = 0o700


def validate_storage_identifier(identifier: str, description: str = "storage identifier") -> str:
    """Return the identifier unchanged if it is a plain name, otherwise raise ValueError."""
    if not isinstance(identifier, str) or not identifier:
        raise ValueError(f"Invalid {description}: it must be a non-empty string")
    if len(identifier) > MAXIMUM_STORAGE_IDENTIFIER_LENGTH:
        raise ValueError(
            f"Invalid {description}: longer than {MAXIMUM_STORAGE_IDENTIFIER_LENGTH} characters"
        )
    if not STORAGE_IDENTIFIER_PATTERN.fullmatch(identifier):
        raise ValueError(
            f"Invalid {description} {identifier!r}: use only letters, digits, '.', '_' and '-', "
            "and do not start with a dot or a dash"
        )
    return identifier


def identifier_from_file_stem(file_stem: str) -> str:
    """Turn a file name stem into a valid identifier component by replacing unusual characters."""
    replaced = UNSAFE_CHARACTER_PATTERN.sub("_", file_stem)
    return replaced[: MAXIMUM_STORAGE_IDENTIFIER_LENGTH - 20]


def resolve_path_inside_directory(directory: Path, file_name: str) -> Path:
    """Join a validated file name onto a directory and assert the result stays inside it."""
    resolved_directory = Path(directory).resolve()
    resolved_path = (resolved_directory / file_name).resolve()
    if resolved_directory not in resolved_path.parents:
        raise ValueError(f"Path {file_name!r} escapes the storage directory")
    return resolved_path


def _create_with_private_mode(path, flags):
    return os.open(path, flags, PRIVATE_FILE_MODE)


def open_private_file(path, mode: str = "w"):
    """Open a file for writing, creating it readable and writable by the owner only."""
    file_handle = open(path, mode, opener=_create_with_private_mode)
    try:
        os.fchmod(file_handle.fileno(), PRIVATE_FILE_MODE)
    except BaseException:
        file_handle.close()
        raise
    return file_handle
