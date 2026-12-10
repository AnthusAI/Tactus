"""
Tactus CLI module.
"""

from __future__ import annotations

import os
from typing import Any

# MLflow prints a hint for coding agents on every import; it is noise in Tactus CLI output.
os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")


def main(*args: Any, **kwargs: Any):
    # Avoid importing tactus.cli.app at package import time.
    # This prevents runpy warnings when running: python -m tactus.cli.app
    from tactus.cli.app import main as _main

    return _main(*args, **kwargs)


__all__ = ["main"]
