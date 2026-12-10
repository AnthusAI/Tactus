import json
import queue

from tactus.adapters.aws_durable import ApprovalDispatcher, build_default_operation_registry
from tests.adapters.aws_durable.reactive_support import ReactiveHarness
from tests.adapters.aws_durable.test_reactive_idle_wait import email

PROBED_DESK = """
local probe = require("probe")

Inbox { sources = {"email"}, dedupe_by = "id" }
Outbox { channels = { email = {} } }

On.event "reply" {
    source = "email",
    handle = function(event)
        probe.record("handled " .. event.id)
        local note = Step.checkpoint(function() return "noted-" .. event.id end)
        Outbox.send { channel = "email", id = "reply-" .. event.id, to = event.from, body = note }
    end
}

On.event "explodes" {
    source = "email",
    when = function(event) return event.subject == "boom" end,
    handle = function(event)
        error("handler exploded for " .. event.id)
    end
}

Procedure { mode = "reactive" }
"""

APPROVAL_DESK = """
Inbox { sources = {"email"}, dedupe_by = "id" }
Outbox { channels = { email = {} } }

On.event "approved_reply" {
    source = "email",
    handle = function(event)
        local approved = Human.approve({
            message = "Reply to " .. event.id .. "?",
            timeout = 3600,
            default = false,
        })
        if approved then
            Outbox.send { channel = "email", id = "reply-" .. event.id, to = event.from, body = "approved" }
        end
    end
}

Procedure { mode = "reactive" }
"""


class HandlerProbe:
    def __init__(self):
        self.recorded = []

    def configurator(self):
        def configure(runtime, scope):
            runtime.python_modules["probe"] = {
                "record": lambda text: self.recorded.append(str(text))
            }

        return configure


def test_each_handler_runs_exactly_once_across_every_replay_and_suspension():
    probe = HandlerProbe()
    with ReactiveHarness(PROBED_DESK, runtime_configurator=probe.configurator()) as harness:
        harness.start()
        harness.wait_until_idle()
        for index in range(3):
            harness.forwarder.forward(email(f"m-{index}", subject="hello"))
            harness.wait_until_idle()
        harness.forwarder.request_stop()
        result = harness.finish()

    assert result.status.value == "SUCCEEDED", result.error
    assert probe.recorded == ["handled m-0", "handled m-1", "handled m-2"]
    assert [message["body"] for message in harness.sink.delivered] == [
        "noted-m-0",
        "noted-m-1",
        "noted-m-2",
    ]


def test_each_event_is_one_child_context_followed_by_one_outbox_drain():
    probe = HandlerProbe()
    with ReactiveHarness(PROBED_DESK, runtime_configurator=probe.configurator()) as harness:
        harness.start()
        harness.wait_until_idle()
        harness.forwarder.forward(email("m-a", subject="hello"))
        harness.wait_until_idle()
        harness.forwarder.forward(email("m-b", subject="hello"))
        harness.wait_until_idle()
        harness.forwarder.request_stop()
        result = harness.finish()

    operation_kinds = [
        (operation.operation_type.value, operation.name) for operation in result.operations
    ]
    handler_contexts = [name for kind, name in operation_kinds if kind == "CONTEXT"]
    assert len(handler_contexts) == 2
    assert all(name.endswith("_reactive_handler") for name in handler_contexts)
    drain_steps = [name for _, name in operation_kinds if name.endswith("_reactive_outbox_drain")]
    assert len(drain_steps) == 2
    wake_callbacks = [name for kind, name in operation_kinds if kind == "CALLBACK"]
    assert wake_callbacks == [f"reactive_wake_{index:05d}" for index in range(len(wake_callbacks))]


def test_a_failing_handler_is_counted_and_the_next_event_still_runs():
    probe = HandlerProbe()
    with ReactiveHarness(PROBED_DESK, runtime_configurator=probe.configurator()) as harness:
        harness.start()
        harness.wait_until_idle()
        harness.forwarder.forward(email("m-bad", subject="boom"))
        harness.wait_until_idle()
        harness.forwarder.forward(email("m-good", subject="hello"))
        harness.wait_until_idle()
        harness.forwarder.request_stop()
        result = harness.finish()

    summary = json.loads(result.result)
    assert summary["failed_handler_count"] == 1
    assert summary["handled_event_count"] == 1
    assert harness.store.pending_event_count() == 0
    assert "reply-m-good" in [message["id"] for message in harness.sink.delivered]


def test_a_handler_can_pause_for_a_person_and_events_arriving_meanwhile_wait_their_turn():
    notices: "queue.Queue" = queue.Queue()
    dispatcher = ApprovalDispatcher([notices.put])
    registry = build_default_operation_registry(approval_dispatcher=dispatcher)
    with ReactiveHarness(APPROVAL_DESK, operation_registry=registry) as harness:
        harness.start()
        harness.wait_until_idle()
        harness.forwarder.forward(email("m-1"))
        first_notice = notices.get(timeout=20)
        harness.settle()
        assert harness.store.pending_event_count() == 1

        harness.forwarder.forward(email("m-2"))
        assert harness.sink.delivered == []

        harness.runner.send_callback_success(
            first_notice.callback_id, json.dumps({"approved": True}).encode()
        )
        second_notice = notices.get(timeout=20)
        harness.settle()
        assert [message["id"] for message in harness.sink.delivered] == ["reply-m-1"]

        harness.runner.send_callback_success(
            second_notice.callback_id, json.dumps({"approved": False}).encode()
        )
        harness.wait_until_idle()
        harness.forwarder.request_stop()
        result = harness.finish()

    assert result.status.value == "SUCCEEDED", result.error
    assert first_notice.message == "Reply to m-1?"
    assert second_notice.message == "Reply to m-2?"
    assert [message["id"] for message in harness.sink.delivered] == ["reply-m-1"]
    assert json.loads(result.result)["handled_event_count"] == 2


def test_a_failed_sink_delivery_keeps_the_message_queued_and_retries_at_the_next_wake():
    probe = HandlerProbe()
    with ReactiveHarness(
        PROBED_DESK,
        runtime_configurator=probe.configurator(),
        delivery_retry_delay_seconds=30.0,
        delivery_attempts=2,
    ) as harness:
        start_time = harness.clock()
        harness.sink.failures_to_raise = 2
        harness.start()
        harness.wait_until_idle()
        harness.forwarder.forward(email("m-1", subject="hello"))
        retry_wake = harness.wait_until_idle()
        assert harness.sink.delivered == []
        assert harness.store.queued_outbound_count() == 1
        assert retry_wake.wake_deadline_epoch_seconds == start_time + 30

        harness.clock.set(retry_wake.wake_deadline_epoch_seconds)
        harness.expire_wake_callback(retry_wake)
        harness.wait_until_idle()
        harness.forwarder.request_stop()
        result = harness.finish()

    assert result.status.value == "SUCCEEDED", result.error
    assert [message["id"] for message in harness.sink.delivered] == ["reply-m-1"]
    assert harness.store.queued_outbound_count() == 0


COUNTING_DESK = """
Inbox { sources = {"email"}, dedupe_by = "id" }
Outbox { channels = { email = {} } }

On.event "count" {
    source = "email",
    handle = function(event)
        local seen = (State.get("seen") or 0) + 1
        State.set("seen", seen)
        Outbox.send { channel = "email", id = "reply-" .. event.id, to = event.from,
                      body = "message #" .. seen }
    end
}

Procedure { mode = "reactive" }
"""


def test_state_set_by_a_handler_survives_suspension_and_replay():
    with ReactiveHarness(COUNTING_DESK) as harness:
        harness.start()
        harness.wait_until_idle()
        for index in range(3):
            harness.forwarder.forward(email(f"m-{index}", subject="hello"))
            harness.wait_until_idle()
        harness.forwarder.request_stop()
        result = harness.finish()

    assert result.status.value == "SUCCEEDED", result.error
    assert [message["body"] for message in harness.sink.delivered] == [
        "message #1",
        "message #2",
        "message #3",
    ]


def test_a_replayed_handler_puts_back_the_state_it_left_without_running_again():
    from types import SimpleNamespace

    from tactus.adapters.aws_durable.reactive_event_loop import DurableReactiveEventLoop
    from tactus.reactive import MemoryInbox
    from tactus.reactive.event_loop import ReactiveSessionState

    procedure_state = {"seen": 0}
    session_state = ReactiveSessionState(inbox=MemoryInbox())
    session_state.read_state_snapshot = lambda: dict(procedure_state)
    session_state.restore_state_snapshot = lambda snapshot: (
        procedure_state.clear(),
        procedure_state.update(snapshot),
    )
    saved_summary = {
        "matched_rule_count": 1,
        "failure": None,
        "outbound_queued": False,
        "state": {"seen": 2},
    }
    replaying_context = SimpleNamespace(checkpoint=lambda function, kind: saved_summary)
    durable_session = SimpleNamespace(execution_context=replaying_context)
    loop = DurableReactiveEventLoop(
        rules=[],
        session_state=session_state,
        convert_event_for_lua=lambda value: value,
        is_stop_signal=lambda result: False,
        clear_checkpoints_after_handler=lambda: None,
        clear_accumulators_after_handler=lambda: None,
        durable_session=durable_session,
    )
    loop._handle_event_durably({"event": {"source": "email", "id": "m-2"}, "sequence": 2}, 0.0)

    assert procedure_state == {"seen": 2}
    assert session_state.handled_event_count == 1
