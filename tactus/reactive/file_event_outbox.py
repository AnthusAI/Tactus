"""An outbox whose queued messages, pacing clock and archive survive a restart."""

import collections
from pathlib import Path
from typing import Any, Iterator

from tactus.reactive.event_outbox import (
    DEFAULT_ARCHIVED_MESSAGE_CAPACITY,
    DEFAULT_MESSAGE_ID_MEMORY_CAPACITY,
    MemoryOutbox,
)
from tactus.reactive.journal_file import (
    DEFAULT_RECORDS_BETWEEN_COMPACTIONS,
    CompactingJournalFile,
)


class FileOutbox(MemoryOutbox):
    """Journals every enqueue and settlement so unsent messages are sent after a restart."""

    def __init__(
        self,
        journal_path: Path,
        archived_message_capacity: int = DEFAULT_ARCHIVED_MESSAGE_CAPACITY,
        message_id_memory_capacity: int = DEFAULT_MESSAGE_ID_MEMORY_CAPACITY,
        records_between_compactions: int = DEFAULT_RECORDS_BETWEEN_COMPACTIONS,
    ):
        super().__init__(
            archived_message_capacity=archived_message_capacity,
            message_id_memory_capacity=message_id_memory_capacity,
        )
        self._journal = CompactingJournalFile(
            journal_path,
            self._live_journal_records,
            records_between_compactions=records_between_compactions,
        )
        self._restore_from_journal()

    def _restore_from_journal(self) -> None:
        for record in self._journal.read_existing_records():
            record_operation = record.get("op")
            if record_operation == "enqueue":
                restored_message = record["message"]
                self._remember_message_id(restored_message["id"])
                self._queues_by_channel.setdefault(
                    restored_message["channel"], collections.deque()
                ).append(restored_message)
            elif record_operation == "settled":
                archived_entry = record["entry"]
                self._remove_from_queue(archived_entry)
                self._archived_messages.append(archived_entry)
                if archived_entry["status"] == "dispatched":
                    self._last_dispatched_at_by_channel[archived_entry["channel"]] = archived_entry[
                        "settled_at_epoch_seconds"
                    ]
            elif record_operation == "seen":
                for remembered_id in record["ids"]:
                    self._remember_message_id(remembered_id)
            elif record_operation == "last_dispatched":
                self._last_dispatched_at_by_channel.update(record["by_channel"])
        if self._journal.journal_path.exists():
            self._journal.compact()

    def _live_journal_records(self) -> Iterator[dict[str, Any]]:
        yield {"op": "seen", "ids": list(self._seen_message_ids)}
        for archived_entry in self._archived_messages:
            yield {"op": "settled", "entry": archived_entry}
        yield {"op": "last_dispatched", "by_channel": dict(self._last_dispatched_at_by_channel)}
        for channel_queue in self._queues_by_channel.values():
            for queued_message in channel_queue:
                yield {"op": "enqueue", "message": queued_message}

    def _journal_enqueue(self, message: dict[str, Any]) -> None:
        self._journal.append({"op": "enqueue", "message": message})

    def _journal_settled(self, archived_entry: dict[str, Any]) -> None:
        self._journal.append({"op": "settled", "entry": archived_entry})

    def _release_journal(self) -> None:
        self._journal.close()
