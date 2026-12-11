"""
The path a policy rule sees for a file action.

Procedure code can spell one file many ways: through `..`, through a symbolic
link, or as an absolute path into its own folder. A rule compares text, so every
spelling of a file has to reach the policy as the same text. The path is resolved
first; a file inside the base directory is then named relative to it, and any
other file by its resolved absolute path.
"""

from __future__ import annotations

import os
from pathlib import Path, PurePath
from typing import Union

BASE_DIRECTORY_ITSELF = "."


def path_as_policy_sees_it(requested_path: str, base_directory: Union[str, Path]) -> str:
    resolved_base_directory = os.path.realpath(str(base_directory))
    resolved_requested_path = os.path.realpath(
        os.path.join(resolved_base_directory, str(requested_path))
    )
    if resolved_requested_path == resolved_base_directory:
        return BASE_DIRECTORY_ITSELF
    if resolved_requested_path.startswith(resolved_base_directory.rstrip(os.sep) + os.sep):
        path_inside_base_directory = os.path.relpath(
            resolved_requested_path, resolved_base_directory
        )
        return PurePath(path_inside_base_directory).as_posix()
    return PurePath(resolved_requested_path).as_posix()
