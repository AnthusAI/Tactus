import threading

import pytest

from tactus.reactive.event_inbox import InMemoryEventInbox


def test_events_come_out_in_arrival_order():
    inbox = InMemoryEventInbox()
    for event_id in ("a", "b", "c"):
        assert inbox.accept({"source": "email", "id": event_id})
    taken_ids = [inbox.take_next_event(timeout_seconds=0)["id"] for _ in range(3)]
    assert taken_ids == ["a", "b", "c"]


def test_taking_from_an_empty_inbox_times_out_with_none():
    assert InMemoryEventInbox().take_next_event(timeout_seconds=0.01) is None


def test_a_waiting_taker_wakes_when_an_event_arrives():
    inbox = InMemoryEventInbox()
    taken_events = []
    taker = threading.Thread(
        target=lambda: taken_events.append(inbox.take_next_event(timeout_seconds=5))
    )
    taker.start()
    inbox.accept({"source": "email", "id": "late"})
    taker.join(timeout=5)
    assert taken_events == [{"source": "email", "id": "late"}]


def test_closing_wakes_waiting_takers_and_rejects_new_events():
    inbox = InMemoryEventInbox()
    taken_events = []
    taker = threading.Thread(
        target=lambda: taken_events.append(inbox.take_next_event(timeout_seconds=None))
    )
    taker.start()
    inbox.close()
    taker.join(timeout=5)
    assert taken_events == [None]
    assert inbox.is_closed()
    assert inbox.accept({"source": "email", "id": "too-late"}) is False


def test_pending_events_are_still_delivered_after_close():
    inbox = InMemoryEventInbox()
    inbox.accept({"source": "email", "id": "queued"})
    inbox.close()
    assert inbox.take_next_event(timeout_seconds=0)["id"] == "queued"
    assert inbox.take_next_event(timeout_seconds=0) is None


def test_archive_keeps_only_the_most_recent_events_up_to_capacity():
    inbox = InMemoryEventInbox(archived_event_capacity=3)
    for index in range(5):
        inbox.archive({"source": "email", "id": str(index)})
    assert [event["id"] for event in inbox.archived_events()] == ["2", "3", "4"]


def test_pending_event_count_tracks_queue_length():
    inbox = InMemoryEventInbox()
    inbox.accept({"source": "email", "id": "1"})
    inbox.accept({"source": "email", "id": "2"})
    assert inbox.pending_event_count() == 2
    inbox.take_next_event(timeout_seconds=0)
    assert inbox.pending_event_count() == 1


def test_a_non_dict_event_is_rejected():
    with pytest.raises(TypeError):
        InMemoryEventInbox().accept("not a dict")
