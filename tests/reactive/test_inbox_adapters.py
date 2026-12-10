import threading

import pytest

from tactus.reactive import FileInbox, MemoryInbox
from tests.reactive.fake_clock import ManualClock


def email(event_id: str) -> dict:
    return {"source": "email", "id": event_id}


@pytest.fixture(params=["memory", "file"])
def build_inbox(request, tmp_path):
    def build(**options):
        if request.param == "memory":
            return MemoryInbox(**options)
        return FileInbox(tmp_path / "inbox.jsonl", **options)

    return build


def test_put_is_idempotent_by_the_configured_dedupe_field(build_inbox):
    inbox = build_inbox(dedupe_by="id")
    assert inbox.put(email("m-1")) is True
    assert inbox.put(email("m-1")) is False
    assert inbox.put(email("m-2")) is True
    assert inbox.pending_event_count() == 2


def test_without_dedupe_field_every_event_is_kept(build_inbox):
    inbox = build_inbox()
    assert inbox.put(email("m-1")) is True
    assert inbox.put(email("m-1")) is True
    assert inbox.pending_event_count() == 2


def test_events_missing_the_dedupe_field_are_never_treated_as_duplicates(build_inbox):
    inbox = build_inbox(dedupe_by="id")
    assert inbox.put({"source": "email"}) is True
    assert inbox.put({"source": "email"}) is True


def test_dedupe_memory_is_bounded(build_inbox):
    inbox = build_inbox(dedupe_by="id", dedupe_memory_capacity=2)
    for event_id in ("a", "b", "c"):
        inbox.put(email(event_id))
    assert inbox.put(email("c")) is False
    assert inbox.put(email("a")) is True


def test_next_returns_events_in_arrival_order(build_inbox):
    inbox = build_inbox()
    inbox.put(email("first"))
    inbox.put(email("second"))
    assert inbox.next(timeout_seconds=0)["id"] == "first"
    assert inbox.next(timeout_seconds=0)["id"] == "second"


def test_next_wakes_at_the_deadline_of_an_injected_clock_without_real_sleeping(build_inbox):
    clock = ManualClock()
    inbox = build_inbox(clock=clock)
    results = []
    waiting_thread = threading.Thread(target=lambda: results.append(inbox.next(timeout_seconds=60)))
    waiting_thread.start()
    clock.advance(61)
    inbox.wake()
    waiting_thread.join(timeout=5)
    assert not waiting_thread.is_alive()
    assert results == [None]


def test_next_with_zero_timeout_returns_none_when_empty(build_inbox):
    assert build_inbox().next(timeout_seconds=0) is None


def test_closing_wakes_a_waiting_reader(build_inbox):
    inbox = build_inbox()
    results = []
    waiting_thread = threading.Thread(target=lambda: results.append(inbox.next(None)))
    waiting_thread.start()
    inbox.close()
    waiting_thread.join(timeout=5)
    assert results == [None]
    assert inbox.put(email("late")) is False


def test_archive_since_filters_by_the_injected_clock(build_inbox):
    clock = ManualClock()
    inbox = build_inbox(clock=clock)
    inbox.archive(email("old"))
    boundary = clock()
    clock.advance(10)
    inbox.archive(email("new"))
    assert [event["id"] for event in inbox.archived()] == ["old", "new"]
    assert [event["id"] for event in inbox.archived(since=boundary)] == ["new"]
    assert "archived_at" in inbox.archived()[0]


def test_archive_since_accepts_iso_text_and_datetimes(build_inbox):
    clock = ManualClock(start_epoch_seconds=1_700_000_000.0)
    inbox = build_inbox(clock=clock)
    inbox.archive(email("a"))
    clock.advance(100)
    archived_at_text = inbox.archived()[0]["archived_at"]
    inbox.archive(email("b"))
    assert [event["id"] for event in inbox.archived(since=archived_at_text)] == ["b"]


def test_archive_is_bounded(build_inbox):
    inbox = build_inbox(archived_event_capacity=3)
    for index in range(10):
        inbox.archive(email(str(index)))
    assert [event["id"] for event in inbox.archived()] == ["7", "8", "9"]


def test_events_are_returned_unchanged(build_inbox):
    inbox = build_inbox()
    inbox.put(email("m-1"))
    assert inbox.next(0) == email("m-1")


def test_file_inbox_redelivers_unfinished_events_after_restart(tmp_path):
    journal_path = tmp_path / "inbox.jsonl"
    first_run = FileInbox(journal_path, dedupe_by="id")
    for event_id in ("done-one", "in-flight", "never-started"):
        first_run.put(email(event_id))
    finished_event = first_run.next(0)
    first_run.done(finished_event)
    first_run.next(0)
    first_run.close()

    second_run = FileInbox(journal_path, dedupe_by="id")
    assert [second_run.next(0)["id"], second_run.next(0)["id"]] == ["in-flight", "never-started"]
    assert second_run.put(email("done-one")) is False
    assert second_run.put(email("brand-new")) is True


def test_file_inbox_keeps_archive_across_restart(tmp_path):
    journal_path = tmp_path / "inbox.jsonl"
    first_run = FileInbox(journal_path)
    first_run.archive(email("kept"))
    first_run.close()
    assert [event["id"] for event in FileInbox(journal_path).archived()] == ["kept"]


def test_file_inbox_disk_use_stays_bounded_while_dedupe_still_works(tmp_path):
    journal_path = tmp_path / "inbox.jsonl"
    inbox = FileInbox(
        journal_path,
        dedupe_by="id",
        archived_event_capacity=10,
        dedupe_memory_capacity=50,
        records_between_compactions=100,
    )
    for index in range(2000):
        inbox.put(email(str(index)))
        inbox.done(inbox.next(0))
        inbox.archive(email(str(index)))
    inbox.close()
    line_count = len(journal_path.read_text().splitlines())
    assert line_count < 400
    reopened = FileInbox(journal_path, dedupe_by="id", dedupe_memory_capacity=50)
    assert reopened.put(email("1999")) is False
    assert len(reopened.archived()) == 10


def test_file_inbox_ignores_a_torn_final_journal_line(tmp_path):
    journal_path = tmp_path / "inbox.jsonl"
    inbox = FileInbox(journal_path)
    inbox.put(email("safe"))
    inbox.close()
    with journal_path.open("a") as journal:
        journal.write('{"op": "put", "sequence": 9, "ev')
    assert FileInbox(journal_path).next(0)["id"] == "safe"


def test_archive_can_be_filtered_by_source(build_inbox):
    inbox = build_inbox()
    inbox.archive({"source": "email", "id": "a"})
    inbox.archive({"source": "outbox", "id": "b"})
    assert [event["id"] for event in inbox.archived(source="outbox")] == ["b"]
