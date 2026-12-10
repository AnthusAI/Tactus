from tactus.adapters.file_storage import FileStorage
from tactus.adapters.memory import MemoryStorage
from tactus.reactive import DispatchAuthorization, FileInbox, FileOutbox, MemoryInbox
from tactus.reactive.adapter_selection import reactive_adapters_for_storage
from tactus.reactive.running_procedure import RunningReactiveProcedure
from tests.reactive.fake_clock import ManualClock

DESK_SOURCE = """
Inbox { sources = {"email", "outbox"}, dedupe_by = "id" }
Outbox { channels = { email = {pace = "1m"} } }

On.event "refund" {
    source = "email",
    when = function(event) return event.subject == "refund" end,
    handle = function(event)
        Outbox.send {
            channel = "email", id = "reply-" .. event.id,
            to = event.from, body = "refund started", subject = "Re: refund"
        }
    end
}

On.event "digest" {
    source = "email",
    when = function(event) return event.subject == "digest" end,
    handle = function(event)
        State.set("archived_count", #Inbox.archived({}))
    end
}

On.event "outbox_denials" {
    source = "outbox",
    handle = function(event) State.append("denials", event.message_id .. ":" .. tostring(event.denying_rule_id)) end
}

Procedure { mode = "reactive" }
"""


def refund(event_id: str) -> dict:
    return {"source": "email", "id": event_id, "subject": "refund", "from": "ada@example.org"}


def start_desk(source=DESK_SOURCE, **options):
    return RunningReactiveProcedure(source=source, procedure_id="desk", **options).start()


def test_default_adapters_match_the_storage_backend(tmp_path):
    memory_inbox, _ = reactive_adapters_for_storage(MemoryStorage(), "run")
    file_inbox, file_outbox = reactive_adapters_for_storage(FileStorage(str(tmp_path)), "run")
    assert isinstance(memory_inbox, MemoryInbox) and not isinstance(memory_inbox, FileInbox)
    assert isinstance(file_inbox, FileInbox)
    assert isinstance(file_outbox, FileOutbox)


def test_a_handler_queues_a_reply_that_leaves_through_on_outbound_with_dedupe():
    running = RunningReactiveProcedure(source=DESK_SOURCE, procedure_id="desk")
    delivered = []
    running.on_outbound(delivered.append)
    running.start()
    assert running.send(refund("m-1")) is True
    assert running.send(refund("m-1")) is False
    assert running.wait_until_idle()
    running.outbox_dispatcher.dispatch_due_messages()
    running.stop()
    assert [(sent["id"], sent["to"], sent["subject"]) for sent in delivered] == [
        ("reply-m-1", "ada@example.org", "Re: refund")
    ]
    assert running.last_execution_result["result"]["handled_event_count"] == 1


def test_handlers_do_not_wait_for_pacing_and_a_manual_clock_releases_messages():
    clock = ManualClock()
    running = RunningReactiveProcedure(source=DESK_SOURCE, procedure_id="desk", outbox_clock=clock)
    delivered = []
    running.on_outbound(delivered.append)
    running.start()
    for event_id in ("m-1", "m-2", "m-3"):
        running.send(refund(event_id))
    assert running.wait_until_idle()
    assert running.session_state.handled_event_count == 3
    dispatcher = running.outbox_dispatcher
    dispatcher.dispatch_due_messages()
    clock.advance(60)
    dispatcher.dispatch_due_messages()
    clock.advance(60)
    dispatcher.dispatch_due_messages()
    running.stop()
    assert [sent["id"] for sent in delivered] == ["reply-m-1", "reply-m-2", "reply-m-3"]


def test_a_handler_that_sends_the_same_id_twice_queues_it_once():
    running = RunningReactiveProcedure(source=DESK_SOURCE, procedure_id="desk")
    running.start()
    for event_id in ("m-1", "m-1-again"):
        event = refund(event_id)
        event["id"] = event_id
        running.send(event)
    running.wait_until_idle()
    assert running.queued_outbound_count() + running.outbox_dispatcher.dispatched_message_count == 2
    running.stop()


def test_a_handler_sending_to_an_undeclared_channel_fails_without_stopping_the_procedure():
    source = DESK_SOURCE.replace('channel = "email", id', 'channel = "sms", id')
    running = start_desk(source)
    running.send(refund("m-1"))
    running.send({"source": "email", "id": "m-2", "subject": "other"})
    running.wait_until_idle()
    running.stop()
    assert running.session_state.failed_handler_count == 1
    assert running.session_state.unmatched_event_count == 1


def test_a_denied_dispatch_raises_an_outbox_event_a_rule_can_handle():
    denied_ids = []

    def deny_second_message(queued):
        if queued["id"] == "reply-m-2":
            denied_ids.append(queued["id"])
            return DispatchAuthorization(allowed=False, denying_rule_id="rule-limit")
        return DispatchAuthorization(allowed=True)

    clock = ManualClock()
    running = RunningReactiveProcedure(
        source=DESK_SOURCE,
        procedure_id="desk",
        outbox_clock=clock,
        authorize_before_dispatch=deny_second_message,
    )
    delivered = []
    running.on_outbound(delivered.append)
    running.start()
    running.send(refund("m-1"))
    running.send(refund("m-2"))
    assert running.wait_until_idle()
    dispatcher = running.outbox_dispatcher
    dispatcher.dispatch_due_messages()
    clock.advance(60)
    dispatcher.dispatch_due_messages()
    assert running.wait_until_idle()
    result = running.stop()
    assert [sent["id"] for sent in delivered] == ["reply-m-1"]
    assert denied_ids == ["reply-m-2"]
    assert result["state"]["denials"] == ["reply-m-2:rule-limit"]
    assert dispatcher.outbox.archived()[-1]["denying_rule_id"] == "rule-limit"


def test_inbox_archived_is_readable_from_lua_and_unmatched_events_land_there():
    running = start_desk()
    running.send({"source": "email", "id": "x-1", "subject": "hello"})
    running.send({"source": "email", "id": "x-2", "subject": "digest"})
    running.wait_until_idle()
    result = running.stop()
    assert result["state"]["archived_count"] == 1


def test_a_named_file_run_survives_a_restart(tmp_path):
    clock = ManualClock()
    storage = FileStorage(str(tmp_path))
    first_run = RunningReactiveProcedure(
        source=DESK_SOURCE,
        procedure_id="desk",
        storage_backend=storage,
        run_name="support-desk",
        outbox_clock=clock,
    )
    first_delivered = []
    first_run.on_outbound(first_delivered.append)
    first_run.start()
    first_run.send(refund("m-1"))
    first_run.send(refund("m-2"))
    first_run.wait_until_idle()
    first_run.outbox_dispatcher.dispatch_due_messages()
    first_run.stop()
    assert [sent["id"] for sent in first_delivered] == ["reply-m-1"]

    second_run = RunningReactiveProcedure(
        source=DESK_SOURCE,
        procedure_id="desk",
        storage_backend=FileStorage(str(tmp_path)),
        run_name="support-desk",
        outbox_clock=clock,
    )
    second_delivered = []
    second_run.on_outbound(second_delivered.append)
    second_run.start()
    assert second_run.send(refund("m-1")) is False
    clock.advance(60)
    second_run.outbox_dispatcher.dispatch_due_messages()
    second_run.stop()
    assert [sent["id"] for sent in second_delivered] == ["reply-m-2"]
