"""
Which calls into Tactus's Python libraries and host modules are policy actions.

The tactus.io readers and writers are file actions on the path they are given,
the web library's searches are web actions, and every call into a module an
application registered is a host call named by its dotted path.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional, Sequence

from tactus.policy.file_action_paths import path_as_policy_sees_it
from tactus.policy.vocabulary import (
    FILE_ACTION_GROUP,
    FILE_READ_ACTION,
    FILE_WRITE_ACTION,
    HOST_ACTION_GROUP,
    HOST_CALL_ACTION,
    WEB_ACTION_GROUP,
)

FILE_READING_FUNCTION_NAMES = frozenset({"read", "exists", "list_dir", "glob", "sheets", "list"})
FUNCTION_NAMES_THAT_TOUCH_NO_FILE = frozenset({"encode", "decode"})
FILE_WRITING_FUNCTION_NAMES = frozenset({"write"})
WEB_ACTIONS_BY_FUNCTION_NAME = {
    "search": "web.search",
    "synthesize": "web.synthesize",
    "deep_research_start": "web.research",
}
DEFAULT_WEB_PROVIDER = "openai"


@dataclass(frozen=True)
class ProcedureCodeAction:
    action_name: str
    action_group: str
    input_arguments: Mapping[str, Any]


def file_action_for_io_call(
    function_name: str, python_arguments: Sequence[Any], base_directory: str
) -> Optional[ProcedureCodeAction]:
    if function_name in FILE_READING_FUNCTION_NAMES:
        action_name = FILE_READ_ACTION
    elif function_name in FILE_WRITING_FUNCTION_NAMES:
        action_name = FILE_WRITE_ACTION
    else:
        return None
    requested_path = str(python_arguments[0]) if python_arguments else ""
    path = path_as_policy_sees_it(requested_path, base_directory)
    return ProcedureCodeAction(action_name, FILE_ACTION_GROUP, {"path": path})


def web_action_for_web_call(
    function_name: str, python_arguments: Sequence[Any]
) -> Optional[ProcedureCodeAction]:
    action_name = WEB_ACTIONS_BY_FUNCTION_NAME.get(function_name)
    if action_name is None:
        return None
    web_arguments = (
        python_arguments[0] if python_arguments and isinstance(python_arguments[0], Mapping) else {}
    )
    return ProcedureCodeAction(
        action_name,
        WEB_ACTION_GROUP,
        {
            "provider": str(web_arguments.get("provider") or DEFAULT_WEB_PROVIDER).lower(),
            "query": str(web_arguments.get("query") or ""),
        },
    )


def procedure_code_action_for_library_call(
    module_name: str,
    function_name: str,
    python_arguments: Sequence[Any],
    base_directory: str,
) -> Optional[ProcedureCodeAction]:
    if module_name.startswith("tactus.io."):
        return file_action_for_io_call(function_name, python_arguments, base_directory)
    if module_name == "tactus.web" or module_name.startswith("tactus.web."):
        return web_action_for_web_call(function_name, python_arguments)
    return None


def host_call_action(dotted_function_path: str) -> ProcedureCodeAction:
    return ProcedureCodeAction(HOST_CALL_ACTION, HOST_ACTION_GROUP, {"name": dotted_function_path})
