import json
import threading

import pytest

from tactus.reactive import DispatchAuthorization, FileOutbox, MemoryOutbox, OutboxDispatcher
from tactus.reactive.outbound_sinks import FileAppendOutboundSink
from tests.reactive.fake_clock import ManualClock

PACED_CHANNELS = {"email": {"pace": "1m"}, "chat": {}}


def message(message_id: str, channel: str = "email") -> dict:
    return {"channel": channel, "id": message_id, "to": "ada@example.org", "body": "hello"}


@pytest.fixture(params=["memory", "file"])
def build_outbox(request, tmp_path):
    def build():
        if request.param == "memory":
            return MemoryOutbox()
        return FileOutbox(tmp_path / "outbox.jsonl")

    return build


def build_dispatcher(outbox, clock, **options):
    dispatcher = OutboxDispatcher(outbox=outbox, clock=clock, **options)
    dispatcher.configure_channels(PACED_CHANNELS)
    delivered = []
    dispatcher.add_sink(delivered.append)
    return dispatcher, delivered


def test_send_returns_without_dispatching_and_dedupes_by_id(build_outbox):
    dispatcher, delivered = build_dispatcher(build_outbox(), ManualClock())
    assert dispatcher.send(message("m-1")) is True
    assert dispatcher.send(message("m-1")) is False
    assert delivered == []
    assert dispatcher.queued_message_count() == 1


def test_send_requires_a_declared_channel_and_all_fields(build_outbox):
    dispatcher, _ = build_dispatcher(build_outbox(), ManualClock())
    with pytest.raises(ValueError, match="not declared"):
        dispatcher.send(message("m-1", channel="sms"))
    with pytest.raises(ValueError, match="'body'"):
        dispatcher.send({"channel": "email", "id": "x", "to": "a"})


def test_send_before_channels_are_declared_fails_clearly():
    dispatcher = OutboxDispatcher()
    with pytest.raises(ValueError, match="Outbox"):
        dispatcher.send(message("m-1"))


def test_paced_channel_dispatches_one_message_per_interval(build_outbox):
    clock = ManualClock()
    dispatcher, delivered = build_dispatcher(build_outbox(), clock)
    for index in range(3):
        dispatcher.send(message(f"m-{index}"))
    assert dispatcher.dispatch_due_messages() == 1
    assert dispatcher.dispatch_due_messages() == 0
    assert dispatcher.seconds_until_next_dispatch() == 60
    clock.advance(59)
    assert dispatcher.dispatch_due_messages() == 0
    clock.advance(1)
    assert dispatcher.dispatch_due_messages() == 1
    clock.advance(60)
    assert dispatcher.dispatch_due_messages() == 1
    assert [sent["id"] for sent in delivered] == ["m-0", "m-1", "m-2"]
    assert dispatcher.seconds_until_next_dispatch() is None


def test_channels_are_paced_independently_and_unpaced_channels_flush_at_once(build_outbox):
    dispatcher, delivered = build_dispatcher(build_outbox(), ManualClock())
    dispatcher.send(message("e-1"))
    dispatcher.send(message("e-2"))
    dispatcher.send(message("c-1", channel="chat"))
    dispatcher.send(message("c-2", channel="chat"))
    dispatcher.dispatch_due_messages()
    dispatcher.dispatch_due_messages()
    assert sorted(sent["id"] for sent in delivered) == ["c-1", "c-2", "e-1"]


def test_a_dispatched_id_is_never_queued_again(build_outbox):
    clock = ManualClock()
    dispatcher, delivered = build_dispatcher(build_outbox(), clock)
    dispatcher.send(message("m-1"))
    dispatcher.dispatch_due_messages()
    assert dispatcher.send(message("m-1")) is False


def test_denied_message_is_not_sent_is_archived_with_rule_id_and_raises_the_denied_path(
    build_outbox,
):
    clock = ManualClock()
    denials = []
    dispatcher, delivered = build_dispatcher(
        build_outbox(),
        clock,
        authorize_before_dispatch=lambda queued: DispatchAuthorization(
            allowed=queued["id"] != "m-bad", denying_rule_id="rule-7", reason="limit"
        ),
        on_denied_send=lambda denied, authorization: denials.append(
            (denied["id"], authorization.denying_rule_id)
        ),
    )
    dispatcher.send(message("m-bad"))
    dispatcher.send(message("m-good"))
    dispatcher.dispatch_due_messages()
    assert delivered == []
    assert denials == [("m-bad", "rule-7")]
    archived = dispatcher.outbox.archived()
    assert archived[0]["status"] == "denied"
    assert archived[0]["denying_rule_id"] == "rule-7"
    assert dispatcher.dispatch_due_messages() == 1
    assert [sent["id"] for sent in delivered] == ["m-good"]


def test_a_denied_send_does_not_start_the_pacing_interval(build_outbox):
    dispatcher, delivered = build_dispatcher(
        build_outbox(),
        ManualClock(),
        authorize_before_dispatch=lambda queued: DispatchAuthorization(
            allowed=queued["id"] != "m-bad"
        ),
    )
    dispatcher.send(message("m-bad"))
    dispatcher.send(message("m-good"))
    dispatcher.dispatch_due_messages()
    assert dispatcher.dispatch_due_messages() == 1
    assert [sent["id"] for sent in delivered] == ["m-good"]


def test_an_authorizer_that_raises_denies_the_send(build_outbox):
    def failing_authorizer(queued):
        raise RuntimeError("policy engine down")

    dispatcher, delivered = build_dispatcher(
        build_outbox(), ManualClock(), authorize_before_dispatch=failing_authorizer
    )
    dispatcher.send(message("m-1"))
    dispatcher.dispatch_due_messages()
    assert delivered == []
    assert dispatcher.outbox.archived()[0]["status"] == "denied"


def test_a_failing_sink_does_not_stop_other_sinks(build_outbox):
    dispatcher, delivered = build_dispatcher(build_outbox(), ManualClock())

    def broken_sink(sent):
        raise OSError("disk full")

    dispatcher.add_sink(broken_sink)
    dispatcher.send(message("m-1"))
    dispatcher.dispatch_due_messages()
    assert [sent["id"] for sent in delivered] == ["m-1"]


def test_file_append_sink_writes_json_lines(tmp_path):
    destination = tmp_path / "nested" / "sent.jsonl"
    dispatcher = OutboxDispatcher(clock=ManualClock())
    dispatcher.configure_channels({"email": {}})
    dispatcher.add_sink(FileAppendOutboundSink(destination))
    dispatcher.send(message("m-1"))
    dispatcher.send(message("m-2"))
    dispatcher.dispatch_due_messages()
    dispatcher.dispatch_due_messages()
    written = [json.loads(line) for line in destination.read_text().splitlines()]
    assert [sent["id"] for sent in written] == ["m-1", "m-2"]


def test_with_no_sink_messages_go_to_the_log(caplog):
    dispatcher = OutboxDispatcher(clock=ManualClock())
    dispatcher.configure_channels({"email": {}})
    dispatcher.send(message("m-1"))
    with caplog.at_level("INFO", logger="tactus.reactive.outbound_sinks"):
        dispatcher.dispatch_due_messages()
    assert "m-1" in caplog.text


def test_file_outbox_survives_restart_with_queue_pacing_and_ids(tmp_path):
    journal_path = tmp_path / "outbox.jsonl"
    clock = ManualClock()
    first_run, delivered = build_dispatcher(FileOutbox(journal_path), clock)
    first_run.send(message("sent-before-restart"))
    first_run.send(message("queued-before-restart"))
    first_run.dispatch_due_messages()
    first_run.outbox.close()

    second_run, delivered_after = build_dispatcher(FileOutbox(journal_path), clock)
    assert second_run.queued_message_count() == 1
    assert second_run.send(message("sent-before-restart")) is False
    assert second_run.dispatch_due_messages() == 0
    clock.advance(60)
    assert second_run.dispatch_due_messages() == 1
    assert [sent["id"] for sent in delivered_after] == ["queued-before-restart"]


def test_file_outbox_disk_use_stays_bounded(tmp_path):
    journal_path = tmp_path / "outbox.jsonl"
    clock = ManualClock()
    outbox = FileOutbox(
        journal_path,
        archived_message_capacity=5,
        message_id_memory_capacity=20,
        records_between_compactions=50,
    )
    dispatcher, _ = build_dispatcher(outbox, clock)
    dispatcher.configure_channels({"chat": {}})
    for index in range(500):
        dispatcher.send(message(f"m-{index}", channel="chat"))
        dispatcher.dispatch_due_messages()
    outbox.close()
    assert len(journal_path.read_text().splitlines()) < 150


def test_background_thread_dispatches_new_messages_and_stops_cleanly():
    dispatcher = OutboxDispatcher()
    dispatcher.configure_channels({"chat": {}})
    delivered = []
    delivery_seen = threading.Event()

    def record_delivery(sent):
        delivered.append(sent)
        delivery_seen.set()

    dispatcher.add_sink(record_delivery)
    dispatcher.start()
    dispatcher.send(message("m-1", channel="chat"))
    assert delivery_seen.wait(timeout=5)
    dispatcher.stop(timeout_seconds=5)
    assert [sent["id"] for sent in delivered] == ["m-1"]


def test_recovered_queue_waits_until_channels_are_declared_before_dispatching(tmp_path):
    journal_path = tmp_path / "outbox.jsonl"
    clock = ManualClock()
    first_run, _ = build_dispatcher(FileOutbox(journal_path), clock)
    first_run.send(message("sent-before-restart"))
    first_run.send(message("queued-before-restart"))
    first_run.dispatch_due_messages()
    first_run.outbox.close()

    second_run = OutboxDispatcher(outbox=FileOutbox(journal_path), clock=clock)
    delivered_after = []
    second_run.add_sink(delivered_after.append)
    assert second_run.dispatch_due_messages() == 0
    assert second_run.seconds_until_next_dispatch() is None
    assert delivered_after == []

    second_run.configure_channels(PACED_CHANNELS)
    assert second_run.dispatch_due_messages() == 0
    clock.advance(60)
    assert second_run.dispatch_due_messages() == 1
    assert [sent["id"] for sent in delivered_after] == ["queued-before-restart"]
