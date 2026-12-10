import threading

import pytest

from tactus.reactive.running_procedure import RunningReactiveProcedure
from tests.reactive.reactive_test_support import TWO_RULE_SOURCE, email_event


def _started(source: str, **options) -> RunningReactiveProcedure:
    return RunningReactiveProcedure(
        source=source.strip(), procedure_id="running_test", **options
    ).start()


def _handled_by(running: RunningReactiveProcedure) -> list[str]:
    return running.stop()["state"].get("handled_by", [])


def test_events_are_handled_serially_in_arrival_order_and_stop_halts_later_rules():
    running = _started(TWO_RULE_SOURCE)
    running.send(email_event("1", "urgent"))
    running.send(email_event("2", "hello"))
    running.send(email_event("3", "urgent"))
    assert running.wait_until_idle()
    assert _handled_by(running) == [
        "urgent_first:1",
        "every_email:2",
        "urgent_first:3",
    ]


def test_without_stop_every_matching_rule_runs_in_declaration_order():
    source = TWO_RULE_SOURCE.replace("return Stop", "")
    running = _started(source)
    running.send(email_event("1", "urgent"))
    assert running.wait_until_idle()
    assert _handled_by(running) == ["urgent_first:1", "every_email:1"]


def test_conflict_first_runs_only_the_first_matching_rule():
    source = TWO_RULE_SOURCE.replace("return Stop", "").replace(
        'Inbox { sources = {"email", "heartbeat"} }',
        'Inbox { sources = {"email", "heartbeat"}, conflict = "first" }',
    )
    running = _started(source)
    running.send(email_event("1", "urgent"))
    assert running.wait_until_idle()
    assert _handled_by(running) == ["urgent_first:1"]


def test_an_event_no_rule_matches_is_archived_and_runs_no_handler():
    running = _started(TWO_RULE_SOURCE)
    running.send({"source": "heartbeat", "id": "h1"})
    assert running.wait_until_idle()
    assert [event["id"] for event in running.archived_events()] == ["h1"]
    final_result = running.stop()
    assert final_result["state"].get("handled_by") is None
    assert final_result["result"]["unmatched_event_count"] == 1


def test_when_nothing_matches_drop_forgets_the_event():
    source = TWO_RULE_SOURCE.replace(
        'Inbox { sources = {"email", "heartbeat"} }',
        'Inbox { sources = {"email", "heartbeat"}, when_nothing_matches = "drop" }',
    )
    running = _started(source)
    running.send({"source": "heartbeat", "id": "h1"})
    assert running.wait_until_idle()
    assert running.archived_events() == []
    running.stop()


def test_send_rejects_a_source_the_inbox_does_not_declare():
    running = _started(TWO_RULE_SOURCE)
    with pytest.raises(ValueError, match="not declared"):
        running.send({"source": "sms", "id": "x"})
    running.stop()


def test_send_rejects_an_event_without_a_source_or_that_is_not_a_dict():
    running = _started(TWO_RULE_SOURCE)
    with pytest.raises(ValueError, match="source"):
        running.send({"id": "x"})
    with pytest.raises(TypeError):
        running.send("nope")
    running.stop()


def test_send_after_stop_reports_the_event_was_not_accepted():
    running = _started(TWO_RULE_SOURCE)
    running.stop()
    assert running.send(email_event("late", "hello")) is False


def test_received_at_is_stamped_on_the_event_the_handler_sees():
    source = """
Inbox { sources = {"email"} }
On.event "stamp" {
    source = "email",
    handle = function(event) State.set("stamped", event.received_at ~= nil) end
}
Procedure { mode = "reactive" }
"""
    running = _started(source)
    running.send(email_event("1", "hello"))
    assert running.wait_until_idle()
    assert running.stop()["state"]["stamped"] is True


def test_a_failing_handler_is_counted_and_later_events_still_run():
    source = """
Inbox { sources = {"email"} }
On.event "sometimes_fails" {
    source = "email",
    handle = function(event)
        if event.subject == "boom" then error("handler exploded") end
        State.append("handled_by", event.id)
    end
}
Procedure { mode = "reactive" }
"""
    running = _started(source)
    running.send(email_event("1", "boom"))
    running.send(email_event("2", "fine"))
    assert running.wait_until_idle()
    final_result = running.stop()
    assert final_result["state"]["handled_by"] == ["2"]
    assert final_result["result"]["failed_handler_count"] == 1
    assert "handler exploded" in running.session_state.recent_handler_failures[0]


def test_a_failing_when_function_counts_as_not_matching_and_other_rules_continue():
    source = """
Inbox { sources = {"email"} }
On.event "broken_condition" {
    source = "email",
    when = function(event) return event.missing.field end,
    handle = function(event) State.append("handled_by", "broken") end
}
On.event "fallback" {
    source = "email",
    handle = function(event) State.append("handled_by", "fallback") end
}
Procedure { mode = "reactive" }
"""
    running = _started(source)
    running.send(email_event("1", "hello"))
    assert running.wait_until_idle()
    assert _handled_by(running) == ["fallback"]


def test_a_startup_body_runs_once_before_events_are_handled():
    source = """
Inbox { sources = {"email"} }
On.event "any" {
    source = "email",
    handle = function(event) State.append("order", "event") end
}
Procedure {
    mode = "reactive",
    function(input)
        State.append("order", "startup")
    end
}
"""
    running = _started(source)
    running.send(email_event("1", "hello"))
    assert running.wait_until_idle()
    assert running.stop()["state"]["order"] == ["startup", "event"]


class _BlockingLogHandler:
    def __init__(self) -> None:
        self.entered_handler = threading.Event()
        self.release_handler = threading.Event()
        self.cost_events: list = []

    def log(self, event) -> None:
        if getattr(event, "message", None) == "inside slow handler":
            self.entered_handler.set()
            assert self.release_handler.wait(timeout=10)


def test_stop_lets_the_handler_in_flight_finish_and_starts_nothing_new():
    source = """
Inbox { sources = {"email"} }
On.event "slow" {
    source = "email",
    handle = function(event)
        Log.info("inside slow handler")
        State.append("finished", event.id)
    end
}
Procedure { mode = "reactive" }
"""
    blocking_log_handler = _BlockingLogHandler()
    running = _started(source, log_handler=blocking_log_handler)
    running.send(email_event("first", "hello"))
    running.send(email_event("second", "hello"))
    assert blocking_log_handler.entered_handler.wait(timeout=10)
    stopper = threading.Thread(target=running.stop)
    stopper.start()
    assert running.session_state.stop_requested.wait(timeout=10)
    blocking_log_handler.release_handler.set()
    stopper.join(timeout=10)
    assert running.last_execution_result["state"]["finished"] == ["first"]
    assert running.last_execution_result["result"]["handled_event_count"] == 1


def test_a_file_that_fails_to_load_raises_when_starting():
    source = """
Inbox { sources = {"email"} }
On.event "bad" { source = "email", when = (1 == 1), handle = function(event) end }
Procedure { mode = "reactive" }
"""
    with pytest.raises(RuntimeError, match="failed to start"):
        _started(source)
