"""
Private per-user location for the control sockets of running procedures.

Sockets live in a directory only the current user can enter, so another local user can
neither pre-create a socket name nor stand in for a runtime.
"""

import glob
import os
import stat
from pathlib import Path
from typing import List

from tactus.adapters.storage_identifiers import PRIVATE_DIRECTORY_MODE, validate_storage_identifier

CONTROL_SOCKET_PREFIX = "tactus-control-"
CONTROL_SOCKET_SUFFIX = ".sock"
LEGACY_CONTROL_SOCKET_PATTERN = "/tmp/tactus-control-*.sock"


class InsecureControlSocketError(RuntimeError):
    """Raised when a control socket or its directory could be controlled by another user."""


def control_socket_directory() -> Path:
    runtime_directory = os.environ.get("XDG_RUNTIME_DIR")
    if runtime_directory:
        return Path(runtime_directory) / "tactus"
    return Path.home() / ".tactus" / "run"


def verify_private_directory(directory: Path) -> None:
    directory_status = os.lstat(directory)
    if not stat.S_ISDIR(directory_status.st_mode):
        raise InsecureControlSocketError(f"{directory} is not a directory")
    if directory_status.st_uid != os.getuid():
        raise InsecureControlSocketError(
            f"Refusing control socket directory {directory}: not owned by the current user"
        )
    if directory_status.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise InsecureControlSocketError(
            f"Refusing control socket directory {directory}: it must not be accessible "
            "to group or other users (expected mode 0700)"
        )


def ensure_private_socket_directory(directory: Path = None) -> Path:
    directory = directory or control_socket_directory()
    directory.parent.mkdir(parents=True, exist_ok=True)
    try:
        directory.mkdir(mode=PRIVATE_DIRECTORY_MODE)
    except FileExistsError:
        pass
    verify_private_directory(directory)
    return directory


def default_control_socket_path(procedure_id: str) -> str:
    validate_storage_identifier(procedure_id, "procedure id")
    socket_directory = ensure_private_socket_directory()
    return str(socket_directory / f"{CONTROL_SOCKET_PREFIX}{procedure_id}{CONTROL_SOCKET_SUFFIX}")


def verify_socket_owned_by_current_user(socket_path: str) -> None:
    socket_status = os.lstat(socket_path)
    if not stat.S_ISSOCK(socket_status.st_mode):
        raise InsecureControlSocketError(f"Refusing {socket_path}: not a Unix socket")
    if socket_status.st_uid != os.getuid():
        raise InsecureControlSocketError(
            f"Refusing {socket_path}: the socket is not owned by the current user"
        )


def discover_control_sockets() -> List[str]:
    socket_directory = control_socket_directory()
    if not socket_directory.is_dir():
        return []
    verify_private_directory(socket_directory)
    candidate_paths = sorted(
        glob.glob(
            os.path.join(
                glob.escape(str(socket_directory)),
                f"{CONTROL_SOCKET_PREFIX}*{CONTROL_SOCKET_SUFFIX}",
            )
        )
    )
    owned_paths = []
    for candidate_path in candidate_paths:
        try:
            verify_socket_owned_by_current_user(candidate_path)
        except (InsecureControlSocketError, OSError):
            continue
        owned_paths.append(candidate_path)
    return owned_paths


def legacy_control_sockets() -> List[str]:
    return sorted(glob.glob(LEGACY_CONTROL_SOCKET_PATTERN))
