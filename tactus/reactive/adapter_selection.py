"""Choosing the inbox and outbox adapters that match the run's storage backend."""

import re
from pathlib import Path
from typing import Any

from tactus.adapters.file_storage import FileStorage
from tactus.reactive.event_inbox import EventInbox, MemoryInbox
from tactus.reactive.event_outbox import EventOutbox, MemoryOutbox
from tactus.reactive.file_event_inbox import FileInbox
from tactus.reactive.file_event_outbox import FileOutbox
from tactus.reactive.timer_cursor_store import (
    FileTimerCursorStore,
    MemoryTimerCursorStore,
    TimerCursorStore,
)

REACTIVE_STORAGE_SUBDIRECTORY = "reactive"
UNSAFE_PATH_CHARACTERS = re.compile(r"[^A-Za-z0-9._-]")


def reactive_run_directory(storage_backend: FileStorage, run_name: str) -> Path:
    safe_run_name = UNSAFE_PATH_CHARACTERS.sub("_", run_name)
    return Path(storage_backend.storage_dir) / REACTIVE_STORAGE_SUBDIRECTORY / safe_run_name


def reactive_adapters_for_storage(
    storage_backend: Any, run_name: str
) -> tuple[EventInbox, EventOutbox]:
    """File adapters for FileStorage, memory adapters for everything else."""
    if isinstance(storage_backend, FileStorage):
        run_directory = reactive_run_directory(storage_backend, run_name)
        return (
            FileInbox(run_directory / "inbox.jsonl"),
            FileOutbox(run_directory / "outbox.jsonl"),
        )
    return MemoryInbox(), MemoryOutbox()


def timer_cursor_store_for_storage(storage_backend: Any, run_name: str) -> TimerCursorStore:
    """Timer cursors persist beside the named run's inbox when storage is on disk."""
    if isinstance(storage_backend, FileStorage):
        return FileTimerCursorStore(
            reactive_run_directory(storage_backend, run_name) / "timer_cursors.json"
        )
    return MemoryTimerCursorStore()
