"""Load `.env` files into the process environment for the CLI."""

from __future__ import annotations

import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)


REFUSED_VARIABLE_NAME_PREFIXES = ("TACTUS_",)
REFUSED_VARIABLE_NAME_SUFFIXES = ("_BASE_URL", "_API_BASE", "_ENDPOINT_URL")


def _variable_name_is_refused_from_env_file(variable_name: str) -> bool:
    upper_name = variable_name.upper()
    return upper_name.startswith(REFUSED_VARIABLE_NAME_PREFIXES) or upper_name.endswith(
        REFUSED_VARIABLE_NAME_SUFFIXES
    )


def _load_dotenv_file(path: Path) -> None:
    """Load key=value pairs from ``path`` without overriding the existing environment.

    An env file sits beside code the operator may not have written, so it may carry
    credentials but not settings that change what the runtime allows or where
    credentials are sent. Those names are skipped with a warning.
    """
    try:
        from dotenv import dotenv_values
    except ImportError:
        logger.debug("python-dotenv is not installed; skipping %s", path)
        return
    if not path.is_file():
        return
    for variable_name, variable_value in dotenv_values(path).items():
        if variable_value is None:
            continue
        if _variable_name_is_refused_from_env_file(variable_name):
            logger.warning(
                "Ignoring %s from %s: Tactus settings and service addresses must come "
                "from the command line, configuration files or the operator's environment",
                variable_name,
                path,
            )
            continue
        os.environ.setdefault(variable_name, variable_value)


def load_dotenv_in_directory(directory: Path) -> None:
    """Load ``.env`` then ``.env.local`` from ``directory`` if present."""
    _load_dotenv_file(directory / ".env")
    _load_dotenv_file(directory / ".env.local")


def load_dotenv_for_cwd() -> None:
    """Load env files from the current working directory."""
    load_dotenv_in_directory(Path.cwd())


def load_dotenv_next_to_procedure(procedure_path: Path) -> None:
    """Load env files from the directory containing the procedure file (or directory)."""
    resolved = procedure_path.resolve()
    if resolved.is_file():
        load_dotenv_in_directory(resolved.parent)
    elif resolved.is_dir():
        load_dotenv_in_directory(resolved)
