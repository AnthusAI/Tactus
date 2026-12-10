"""An inbox whose events, archive and deduplication memory survive a restart."""

import collections
import time
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from tactus.reactive.event_inbox import (
    DEFAULT_ARCHIVED_EVENT_CAPACITY,
    DEFAULT_DEDUPE_MEMORY_CAPACITY,
    MemoryInbox,
)
from tactus.reactive.journal_file import (
    DEFAULT_RECORDS_BETWEEN_COMPACTIONS,
    CompactingJournalFile,
)


class FileInbox(MemoryInbox):
    """Journals every put, done and archive so an unfinished event is redelivered on restart."""

    def __init__(
        self,
        journal_path: Path,
        archived_event_capacity: int = DEFAULT_ARCHIVED_EVENT_CAPACITY,
        dedupe_memory_capacity: int = DEFAULT_DEDUPE_MEMORY_CAPACITY,
        clock: Callable[[], float] = time.time,
        dedupe_by: Optional[str] = None,
        records_between_compactions: int = DEFAULT_RECORDS_BETWEEN_COMPACTIONS,
    ):
        super().__init__(
            archived_event_capacity=archived_event_capacity,
            dedupe_memory_capacity=dedupe_memory_capacity,
            clock=clock,
            dedupe_by=dedupe_by,
        )
        self._journal = CompactingJournalFile(
            journal_path,
            self._live_journal_records,
            records_between_compactions=records_between_compactions,
        )
        self._events_awaiting_done: collections.OrderedDict[int, dict[str, Any]] = (
            collections.OrderedDict()
        )
        self._restore_from_journal()

    def _restore_from_journal(self) -> None:
        for record in self._journal.read_existing_records():
            record_operation = record.get("op")
            if record_operation == "put":
                self._events_awaiting_done[record["sequence"]] = record["event"]
                if record.get("dedupe_key") is not None:
                    self._remember_dedupe_key(record["dedupe_key"])
            elif record_operation == "done":
                self._events_awaiting_done.pop(record["sequence"], None)
            elif record_operation == "archive":
                self._archived_entries.append((record["archived_at"], record["event"]))
            elif record_operation == "seen":
                for remembered_key in record["keys"]:
                    self._remember_dedupe_key(remembered_key)
            elif record_operation == "sequence":
                self._next_sequence = max(self._next_sequence, record["next"])
        self._pending_events.extend(self._events_awaiting_done.items())
        highest_sequence = max(self._events_awaiting_done, default=0)
        self._next_sequence = max(self._next_sequence, highest_sequence + 1)
        if self._journal.journal_path.exists():
            self._journal.compact()

    def _live_journal_records(self) -> Iterator[dict[str, Any]]:
        yield {"op": "sequence", "next": self._next_sequence}
        yield {"op": "seen", "keys": list(self._seen_dedupe_keys)}
        for archived_at, archived_event in self._archived_entries:
            yield {"op": "archive", "archived_at": archived_at, "event": archived_event}
        for sequence, event_awaiting_done in self._events_awaiting_done.items():
            yield {"op": "put", "sequence": sequence, "event": event_awaiting_done}

    def _journal_put(self, sequence: int, event: dict[str, Any], dedupe_key: Optional[str]) -> None:
        self._events_awaiting_done[sequence] = event
        self._journal.append(
            {"op": "put", "sequence": sequence, "event": event, "dedupe_key": dedupe_key}
        )

    def _journal_done(self, sequence: int) -> None:
        self._events_awaiting_done.pop(sequence, None)
        self._journal.append({"op": "done", "sequence": sequence})

    def _journal_archive(self, archived_at: float, archived_event: dict[str, Any]) -> None:
        self._journal.append({"op": "archive", "archived_at": archived_at, "event": archived_event})

    def _release_journal(self) -> None:
        self._journal.close()
