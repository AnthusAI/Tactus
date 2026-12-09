"""Outside-in specifications for the local reactive front doors and the paced outbox."""

import io
import json
import os
import tempfile
import textwrap

from behave import given, then, when

from tactus.adapters.file_storage import FileStorage
from tactus.adapters.memory import MemoryStorage
from tactus.reactive import DispatchAuthorization
from tactus.reactive.command_line_runner import run_reactive_from_command_line
from tactus.reactive.running_procedure import RunningReactiveProcedure
from tactus.reactive.unix_socket_front_door import UnixSocketFrontDoor, send_event_to_named_run

LOCAL_DESK_SOURCE = """
Inbox { sources = {"email", "outbox"}, dedupe_by = "id" }
Outbox { channels = { email = {pace = "1m"} } }

On.event "answer" {
    source = "email",
    handle = function(event)
        State.append("handled", event.id)
        Outbox.send { channel = "email", id = "reply-" .. (event.thread or event.id), to = "ada", body = "hi" }
    end
}

On.event "outbox_problem" {
    source = "outbox",
    handle = function(event) State.append("outbox_events", event.message_id) end
}

Procedure { mode = "reactive" }
"""


class AdvancingClock:
    def __init__(self):
        self.current_epoch_seconds = 2_000_000.0

    def __call__(self):
        return self.current_epoch_seconds

    def advance(self, seconds):
        self.current_epoch_seconds += seconds


def _desk_source():
    return textwrap.dedent(LOCAL_DESK_SOURCE).strip()


def _start_desk(context, **options):
    context.desk_clock = AdvancingClock()
    context.desk_delivered = []
    options.setdefault("outbox_clock", context.desk_clock)
    context.desk = RunningReactiveProcedure(
        source=_desk_source(), procedure_id="local-desk", **options
    )
    context.desk.on_outbound(context.desk_delivered.append)
    context.desk.start()
    return context.desk


def _email(event_id):
    return {"source": "email", "id": event_id, "subject": "hello"}


def _handled_ids(context):
    result = context.desk.stop()
    return result["state"].get("handled", [])


@given("a local desk procedure deduplicating on event id")
def step_desk_deduplicating(context):
    _start_desk(context)


@when('the Python API sends two events with id "{event_id}"')
def step_python_sends_duplicates(context, event_id):
    context.desk.send(_email(event_id))
    context.desk.send(_email(event_id))
    context.desk.wait_until_idle()


@then('the local desk handled the id "{event_id}" exactly once')
def step_handled_exactly_once(context, event_id):
    assert _handled_ids(context).count(event_id) == 1


@given("a local desk procedure listening on a named socket")
def step_desk_on_socket(context):
    context.socket_directory = tempfile.TemporaryDirectory(prefix="tcts")
    context.add_cleanup(context.socket_directory.cleanup)
    os.environ["TACTUS_RUN_DIR"] = os.path.join(context.socket_directory.name, "run")
    context.add_cleanup(os.environ.pop, "TACTUS_RUN_DIR", None)
    _start_desk(context)
    context.desk_front_door = UnixSocketFrontDoor("local-desk", context.desk.send).start()
    context.add_cleanup(context.desk_front_door.stop)


@when('the socket command sends two events with id "{event_id}"')
def step_socket_sends_duplicates(context, event_id):
    for _ in range(2):
        send_event_to_named_run("local-desk", json.dumps(_email(event_id)))
    context.desk.wait_until_idle()


@when('two JSON lines with id "{event_id}" are piped in and the input ends')
def step_piped_duplicates(context, event_id):
    context.desk.stop()
    pipe_lines = "\n".join(json.dumps(_email(event_id)) for _ in range(2)) + "\n"
    procedure_directory = tempfile.TemporaryDirectory()
    context.add_cleanup(procedure_directory.cleanup)
    procedure_path = os.path.join(procedure_directory.name, "local_desk.tac")
    with open(procedure_path, "w", encoding="utf-8") as procedure_file:
        procedure_file.write(_desk_source())
    context.piped_errors = io.StringIO()
    context.piped_output = io.StringIO()
    from pathlib import Path

    context.piped_exit_code = run_reactive_from_command_line(
        Path(procedure_path),
        MemoryStorage(),
        events_source="-",
        input_stream=io.StringIO(pipe_lines),
        output_stream=context.piped_output,
        error_stream=context.piped_errors,
        install_signal_handlers=False,
    )


@then('the piped run handled the id "{event_id}" exactly once')
def step_piped_handled_once(context, event_id):
    assert "accepted: 1, duplicates ignored: 1" in context.piped_errors.getvalue()
    assert context.piped_output.getvalue().count(f"reply-{event_id}") == 1


@then("the piped run stopped cleanly after draining")
def step_piped_stopped_cleanly(context):
    assert context.piped_exit_code == 0


@given("a local desk procedure whose email channel is paced at one message per minute")
def step_desk_paced(context):
    _start_desk(context)


@when("handlers queue three replies and one duplicate of the first reply id")
def step_queue_replies(context):
    for event in (
        _email("m-1"),
        _email("m-2"),
        _email("m-3"),
        {**_email("m-4"), "thread": "m-1"},
    ):
        context.desk.send(event)
    context.desk.wait_until_idle()
    context.handled_before_any_reply = context.desk.session_state.handled_event_count
    context.delivered_before_pacing = len(context.desk_delivered)


@then("all handlers finished while at most the first reply had left")
def step_handlers_finished_first(context):
    assert context.handled_before_any_reply == 4
    assert context.delivered_before_pacing <= 1


@then("the replies leave one minute apart in queue order")
def step_replies_paced(context):
    dispatcher = context.desk.outbox_dispatcher
    for _ in range(3):
        dispatcher.dispatch_due_messages()
        context.desk_clock.advance(60)
    dispatched = dispatcher.outbox.archived()
    assert [entry["id"] for entry in dispatched] == ["reply-m-1", "reply-m-2", "reply-m-3"]
    settled_times = [entry["settled_at_epoch_seconds"] for entry in dispatched]
    assert settled_times[1] - settled_times[0] >= 60
    assert settled_times[2] - settled_times[1] >= 60


@then("the duplicate reply id was dropped")
def step_duplicate_reply_dropped(context):
    context.desk.outbox_dispatcher.dispatch_due_messages()
    assert context.desk.queued_outbound_count() == 0
    assert len(context.desk_delivered) == 3
    context.desk.stop()


@given('a local desk procedure whose dispatch authorization denies the reply for "{event_id}"')
def step_desk_denying(context, event_id):
    def deny_one_reply(queued):
        if queued["id"] == f"reply-{event_id}":
            return DispatchAuthorization(allowed=False, denying_rule_id="rule-limit")
        return DispatchAuthorization(allowed=True)

    _start_desk(context, authorize_before_dispatch=deny_one_reply)


@when('handlers queue replies for "{first_id}" and "{second_id}" and the dispatcher runs')
def step_queue_and_dispatch(context, first_id, second_id):
    context.desk.send(_email(first_id))
    context.desk.send(_email(second_id))
    context.desk.wait_until_idle()
    dispatcher = context.desk.outbox_dispatcher
    dispatcher.dispatch_due_messages()
    context.desk_clock.advance(60)
    dispatcher.dispatch_due_messages()
    context.desk.wait_until_idle()


@then('only the reply for "{event_id}" left')
def step_only_one_reply_left(context, event_id):
    assert [sent["id"] for sent in context.desk_delivered] == [f"reply-{event_id}"]


@then('the denied reply was archived with rule id "{rule_id}"')
def step_denied_archived(context, rule_id):
    archived_denials = [
        entry
        for entry in context.desk.outbox_dispatcher.outbox.archived()
        if entry["status"] == "denied"
    ]
    assert [entry["denying_rule_id"] for entry in archived_denials] == [rule_id]


@then('an event from source "outbox" reached a handler')
def step_outbox_event_handled(context):
    result = context.desk.stop()
    assert result["state"]["outbox_events"] == ["reply-m-2"]


@given(
    'a named local desk run with file storage that handled "{event_id}" and left reply "{second_id}" queued'
)
def step_named_file_run(context, event_id, second_id):
    context.storage_directory = tempfile.TemporaryDirectory()
    context.add_cleanup(context.storage_directory.cleanup)
    _start_desk(
        context,
        storage_backend=FileStorage(context.storage_directory.name),
        run_name="local-desk",
    )
    context.desk.send(_email(event_id))
    context.desk.send(_email(second_id))
    context.desk.wait_until_idle()
    context.desk.outbox_dispatcher.dispatch_due_messages()
    context.desk.stop()
    context.first_run_delivered = list(context.desk_delivered)


@when("the named local desk run is started again")
def step_restart_named_run(context):
    first_clock = context.desk_clock
    _start_desk(
        context,
        storage_backend=FileStorage(context.storage_directory.name),
        run_name="local-desk",
        outbox_clock=first_clock,
    )


@then('the earlier event id "{event_id}" is still deduplicated')
def step_earlier_id_deduplicated(context, event_id):
    assert context.desk.send(_email(event_id)) is False


@then("the queued reply leaves after its pacing interval")
def step_queued_reply_leaves(context):
    context.desk_clock.advance(60)
    context.desk.outbox_dispatcher.dispatch_due_messages()
    context.desk.stop()
    assert [sent["id"] for sent in context.first_run_delivered] == ["reply-m-1"]
    assert [sent["id"] for sent in context.desk_delivered] == ["reply-m-2"]
