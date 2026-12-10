"""Outside-in specifications for reactive procedures."""

import gc
import textwrap
import threading
import tracemalloc

from behave import given, then, when

from tactus.adapters.memory import MemoryStorage
from tactus.reactive.running_procedure import RunningReactiveProcedure
from tactus.validation.validator import TactusValidator, ValidationMode

REFUND_DESK_SOURCE = """
Inbox { sources = {"email"} }
On.event "refund_request" {
    source = "email",
    when = function(event) return string.find(string.lower(event.subject), "refund") ~= nil end,
    handle = function(event) State.append("refunds_handled", event.id) end
}
Procedure { mode = "reactive" }
"""

STOP_ORDER_SOURCE = """
Inbox { sources = {"email"} }
On.event "first_rule" {
    source = "email",
    handle = function(event)
        State.append("rules_run", "first:" .. event.id)
        return Stop
    end
}
On.event "second_rule" {
    source = "email",
    handle = function(event) State.append("rules_run", "second:" .. event.id) end
}
Procedure { mode = "reactive" }
"""

BLOCKED_HANDLER_SOURCE = """
Inbox { sources = {"email"} }
On.event "slow" {
    source = "email",
    handle = function(event)
        Log.info("inside blocked handler")
        State.append("finished", event.id)
    end
}
Procedure { mode = "reactive" }
"""

APPROVAL_SOURCE = """
Inbox { sources = {"email"} }
On.event "needs_approval" {
    source = "email",
    handle = function(event)
        local approved = Human.approve({message = "Approve " .. event.id .. "?"})
        State.append("approvals", event.id .. ":" .. tostring(approved))
    end
}
Procedure { mode = "reactive" }
"""

TOOL_AND_CHECKPOINT_SOURCE = """
Inbox { sources = {"email"} }
echo_subject = Tool {
    description = "Echo a subject",
    input = { text = field.string{required = true} },
    function(args) return args.text end
}
On.event "work" {
    source = "email",
    handle = function(event)
        local doubled_length = checkpoint(function() return #event.subject * 2 end)
        echo_subject({text = event.subject})
        State.set("last_length", doubled_length)
    end
}
Procedure { mode = "reactive" }
"""

FLAT_MEMORY_HEAP_LIMIT_BYTES = 1_000_000


class BlockingLogHandler:
    def __init__(self):
        self.entered_handler = threading.Event()
        self.release_handler = threading.Event()
        self.cost_events = []

    def log(self, event):
        if getattr(event, "message", None) == "inside blocked handler":
            self.entered_handler.set()
            self.release_handler.wait(timeout=10)


class ApprovalPausesOnceHandler:
    def __init__(self):
        self.request_count = 0

    def request_interaction(self, procedure_id, request, execution_context=None):
        import datetime

        from tactus.core.exceptions import ProcedureWaitingForHuman
        from tactus.protocols.models import HITLResponse

        self.request_count += 1
        if self.request_count == 1:
            raise ProcedureWaitingForHuman(procedure_id, "pending-message")
        return HITLResponse(value=True, responded_at=datetime.datetime.now(datetime.timezone.utc))

    def check_pending_response(self, procedure_id, message_id):
        return None

    def cancel_pending_request(self, procedure_id, message_id):
        return None


def _start(context, source, **options):
    context.reactive_running = RunningReactiveProcedure(
        source=textwrap.dedent(source).strip(),
        procedure_id="reactive-feature",
        **options,
    ).start()
    return context.reactive_running


def _email(event_id, subject):
    return {"source": "email", "id": event_id, "subject": subject}


@given("a reactive procedure file with an Inbox, an On.event rule and no body function")
def step_reactive_file(context):
    context.reactive_source = textwrap.dedent(REFUND_DESK_SOURCE).strip()


@when("the reactive procedure file is validated")
def step_validate_reactive_file(context):
    context.reactive_validation = TactusValidator().validate(
        context.reactive_source, ValidationMode.FULL
    )


@then("reactive validation succeeds")
def step_validation_succeeds(context):
    errors = [error.message for error in context.reactive_validation.errors]
    assert context.reactive_validation.valid, errors


@then("the procedure is in reactive mode")
def step_procedure_in_reactive_mode(context):
    assert context.reactive_validation.registry.procedure_mode == "reactive"


@given("a running reactive procedure with an On.event rule for refund requests")
def step_running_refund_desk(context):
    _start(context, REFUND_DESK_SOURCE)


@when('an email with the subject "{subject}" is sent into the running procedure')
def step_send_email(context, subject):
    context.reactive_running.send(_email("m-1041", subject))
    assert context.reactive_running.wait_until_idle()


@then("the refund handler ran once for that email")
def step_refund_handler_ran(context):
    final_result = context.reactive_running.stop()
    assert final_result["state"]["refunds_handled"] == ["m-1041"]


@then("no handler ran")
def step_no_handler_ran(context):
    context.reactive_final_result = context.reactive_running.stop()
    assert "refunds_handled" not in context.reactive_final_result["state"]


@then("the event appears in the archive")
def step_event_archived(context):
    archived_ids = [event["id"] for event in context.reactive_running.archived_events()]
    assert archived_ids == ["m-1041"]


@given("a running reactive procedure with two matching On.event rules where the first returns Stop")
def step_running_stop_rules(context):
    _start(context, STOP_ORDER_SOURCE)


@when("two events are sent into the running procedure")
def step_send_two_events(context):
    context.reactive_running.send(_email("1", "first"))
    context.reactive_running.send(_email("2", "second"))
    assert context.reactive_running.wait_until_idle()
    context.reactive_final_result = context.reactive_running.stop()


@then("the events were handled in arrival order")
def step_events_in_order(context):
    rules_run = context.reactive_final_result["state"]["rules_run"]
    assert [entry.split(":")[1] for entry in rules_run] == ["1", "2"]


@then("only the first rule ran for each event")
def step_only_first_rule(context):
    rules_run = context.reactive_final_result["state"]["rules_run"]
    assert all(entry.startswith("first:") for entry in rules_run)


@given('a running reactive procedure whose handler is blocked on event "{event_id}"')
def step_running_blocked_handler(context, event_id):
    context.blocking_log_handler = BlockingLogHandler()
    _start(context, BLOCKED_HANDLER_SOURCE, log_handler=context.blocking_log_handler)
    context.reactive_running.send(_email(event_id, "hello"))
    assert context.blocking_log_handler.entered_handler.wait(timeout=10)


@when("stop is requested on the running procedure")
def step_request_stop(context):
    context.stopper = threading.Thread(target=context.reactive_running.stop)
    context.stopper.start()
    assert context.reactive_running.session_state.stop_requested.wait(timeout=10)


@when("the handler is released")
def step_release_handler(context):
    context.blocking_log_handler.release_handler.set()
    context.stopper.join(timeout=10)


@then('the handler for "{event_id}" finished cleanly before the procedure exited')
def step_handler_finished(context, event_id):
    final_result = context.reactive_running.last_execution_result
    assert final_result["state"]["finished"] == [event_id]
    assert not context.reactive_running.is_running()


@given("a running reactive procedure whose handler calls Human.approve")
def step_running_approval(context):
    context.reactive_storage = MemoryStorage()
    _start(
        context,
        APPROVAL_SOURCE,
        storage_backend=context.reactive_storage,
        hitl_handler=ApprovalPausesOnceHandler(),
    )


@when("an event triggers the handler and approval is pending")
def step_event_pauses_for_approval(context):
    context.reactive_running.send(_email("m-1041", "Refund please"))
    assert context.reactive_running.wait_until_idle()


@then("the handler's checkpoints are preserved while paused")
def step_checkpoints_preserved(context):
    assert context.reactive_running.paused_status == "WAITING_FOR_HUMAN"
    metadata = context.reactive_storage.load_procedure_metadata("reactive-feature")
    assert len(metadata.execution_log) >= 1
    assert context.reactive_running.session_state.in_flight_event["id"] == "m-1041"


@when("approval resumes the handler")
def step_resume_handler(context):
    context.reactive_running.resume()
    assert context.reactive_running.wait_until_idle()
    context.reactive_final_result = context.reactive_running.stop()


@then("the handler completes and its checkpoints are cleared")
def step_handler_completes(context):
    assert context.reactive_final_result["state"]["approvals"] == ["m-1041:true"]
    metadata = context.reactive_storage.load_procedure_metadata("reactive-feature")
    assert len(metadata.execution_log) == 0


@given("a running reactive procedure whose handler calls a tool and a checkpoint")
def step_running_tool_and_checkpoint(context):
    _start(context, TOOL_AND_CHECKPOINT_SOURCE)


@when("{event_count:d} events are handled after a warm-up")
def step_handle_many_events(context, event_count):
    running = context.reactive_running

    def feed(count, prefix):
        for index in range(count):
            running.send(_email(f"{prefix}-{index}", f"Refund please {index}"))
        assert running.wait_until_idle(timeout_seconds=120)

    feed(200, "warm")
    gc.collect()
    tracemalloc.start()
    try:
        heap_before = tracemalloc.get_traced_memory()[0]
        feed(event_count, "measured")
        gc.collect()
        context.heap_growth_bytes = tracemalloc.get_traced_memory()[0] - heap_before
    finally:
        tracemalloc.stop()
    running.stop()


@then("heap growth stays under the flat-memory limit")
def step_heap_flat(context):
    assert context.heap_growth_bytes < FLAT_MEMORY_HEAP_LIMIT_BYTES, context.heap_growth_bytes
