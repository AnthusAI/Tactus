"""Append-only JSON lines journals that compact themselves so disk use stays bounded."""

import json
import os
from pathlib import Path
from typing import IO, Any, Callable, Iterable, Iterator, Optional

DEFAULT_RECORDS_BETWEEN_COMPACTIONS = 5000


class CompactingJournalFile:
    """Records are appended and flushed one by one; compaction rewrites the live state."""

    def __init__(
        self,
        journal_path: Path,
        live_records_provider: Callable[[], Iterable[dict[str, Any]]],
        records_between_compactions: int = DEFAULT_RECORDS_BETWEEN_COMPACTIONS,
    ):
        self.journal_path = Path(journal_path)
        self._live_records_provider = live_records_provider
        self._records_between_compactions = records_between_compactions
        self._records_since_compaction = 0
        self._journal_handle: Optional[IO[str]] = None

    def read_existing_records(self) -> Iterator[dict[str, Any]]:
        if not self.journal_path.exists():
            return
        with self.journal_path.open("r", encoding="utf-8") as existing_journal:
            for journal_line in existing_journal:
                journal_line = journal_line.strip()
                if not journal_line:
                    continue
                try:
                    record = json.loads(journal_line)
                except json.JSONDecodeError:
                    continue
                if isinstance(record, dict):
                    yield record

    def append(self, record: dict[str, Any]) -> None:
        journal_handle = self._open_handle()
        journal_handle.write(json.dumps(record, default=str) + "\n")
        journal_handle.flush()
        self._records_since_compaction += 1
        if self._records_since_compaction >= self._records_between_compactions:
            self.compact()

    def compact(self) -> None:
        self.close()
        self.journal_path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = self.journal_path.with_suffix(self.journal_path.suffix + ".compacting")
        with temporary_path.open("w", encoding="utf-8") as compacted_journal:
            for live_record in self._live_records_provider():
                compacted_journal.write(json.dumps(live_record, default=str) + "\n")
        os.replace(temporary_path, self.journal_path)
        self._records_since_compaction = 0

    def close(self) -> None:
        if self._journal_handle is not None:
            self._journal_handle.close()
            self._journal_handle = None

    def _open_handle(self) -> IO[str]:
        if self._journal_handle is None:
            self.journal_path.parent.mkdir(parents=True, exist_ok=True)
            self._journal_handle = self.journal_path.open("a", encoding="utf-8")
        return self._journal_handle
