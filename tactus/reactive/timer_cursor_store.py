"""Where a timer remembers when it last fired, so a restart neither repeats nor forgets."""

import json
import os
import threading
from pathlib import Path
from typing import Any, Optional, Protocol


class TimerCursorStore(Protocol):
    def load(self, timer_name: str) -> Optional[dict[str, float]]: ...

    def save(self, timer_name: str, cursor: dict[str, float]) -> None: ...


class MemoryTimerCursorStore:
    def __init__(self) -> None:
        self._cursors: dict[str, dict[str, float]] = {}
        self._lock = threading.Lock()

    def load(self, timer_name: str) -> Optional[dict[str, float]]:
        with self._lock:
            cursor = self._cursors.get(timer_name)
            return dict(cursor) if cursor is not None else None

    def save(self, timer_name: str, cursor: dict[str, float]) -> None:
        with self._lock:
            self._cursors[timer_name] = dict(cursor)


class FileTimerCursorStore:
    """Keeps every timer cursor of one named run in a single JSON file, replaced atomically."""

    def __init__(self, cursor_file_path: Path):
        self._cursor_file_path = Path(cursor_file_path)
        self._lock = threading.Lock()

    def load(self, timer_name: str) -> Optional[dict[str, float]]:
        with self._lock:
            return self._read_all_cursors().get(timer_name)

    def save(self, timer_name: str, cursor: dict[str, float]) -> None:
        with self._lock:
            all_cursors = self._read_all_cursors()
            all_cursors[timer_name] = dict(cursor)
            self._cursor_file_path.parent.mkdir(parents=True, exist_ok=True)
            temporary_path = self._cursor_file_path.with_suffix(".json.tmp")
            temporary_path.write_text(json.dumps(all_cursors, sort_keys=True), encoding="utf-8")
            os.replace(temporary_path, self._cursor_file_path)

    def _read_all_cursors(self) -> dict[str, Any]:
        try:
            return json.loads(self._cursor_file_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return {}
