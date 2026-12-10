from tactus.reactive.running_procedure import RunningReactiveProcedure
from tests.reactive.fake_clock import ManualClock

OUTBOX_LIMIT_POLICY = """
@id("baseline")
permit (principal, action, resource);

@id("three_outbound_messages_per_day")
forbid (principal, action == Tactus::Action::"outbox.send", resource)
when temporal {
    3 <= count for (t: Timepoint). where (
        formerly within 24h (Tactus::Action::"outbox.send"::response{ input.channel: _ } && tp(t))
    )
};
"""

UNTRUSTED_PROVENANCE_POLICY = """
@id("baseline")
permit (principal, action, resource);

@id("no_outbound_right_after_untrusted_event")
forbid (principal, action == Tactus::Action::"outbox.send", resource)
when temporal {
    formerly within 5m Tactus::Action::"event.receive"::response{ input.source: "untrusted_webhook" }
};
"""


def desk_source(policy_text: str, sources: str = '{"email", "untrusted_webhook"}') -> str:
    return f"""
Inbox {{ sources = {sources}, dedupe_by = "id" }}
Outbox {{ channels = {{ email = {{pace = "1m"}} }} }}

Policy([[{policy_text}]])

On.event "reply" {{
    source = "email",
    handle = function(event)
        Outbox.send {{ channel = "email", id = "reply-" .. event.id, to = "a@example.org", body = "hi" }}
    end
}}

On.event "from_webhook" {{
    source = "untrusted_webhook",
    handle = function(event)
        Outbox.send {{ channel = "email", id = "hook-" .. event.id, to = "a@example.org", body = "hi" }}
    end
}}

On.event "send_denied" {{
    source = "outbox",
    handle = function(event)
        State.append("denials", event.message_id .. ":" .. tostring(event.denying_rule_id) .. ":" .. event.kind)
    end
}}

Procedure {{ mode = "reactive" }}
"""


def run_desk(policy_text: str):
    clock = ManualClock()
    running = RunningReactiveProcedure(
        source=desk_source(policy_text), procedure_id="policy-desk", outbox_clock=clock
    )
    delivered = []
    running.on_outbound(delivered.append)
    running.start()
    return running, clock, delivered


def settle_all_messages(running, clock, message_count):
    for _ in range(message_count):
        running.outbox_dispatcher.dispatch_due_messages()
        clock.advance(61)


def test_the_fourth_message_is_denied_at_dispatch_and_reported_back_as_an_outbox_event():
    running, clock, delivered = run_desk(OUTBOX_LIMIT_POLICY)
    for message_number in range(1, 5):
        running.send({"source": "email", "id": f"m-{message_number}"})
    assert running.wait_until_idle()
    settle_all_messages(running, clock, 4)
    assert running.wait_until_idle()
    running.stop()
    assert [sent["id"] for sent in delivered] == ["reply-m-1", "reply-m-2", "reply-m-3"]
    assert running.outbox_dispatcher.denied_message_count == 1
    denied_archive = [
        archived
        for archived in running.outbox_dispatcher.outbox.archived()
        if archived.get("status") == "denied"
    ]
    assert denied_archive[0]["id"] == "reply-m-4"
    assert denied_archive[0]["denying_rule_id"] == "three_outbound_messages_per_day"
    assert "three_outbound_messages_per_day" in denied_archive[0]["denial_reason"]


def test_the_denial_event_reaches_a_rule_with_the_send_denied_kind():
    running, clock, _ = run_desk(OUTBOX_LIMIT_POLICY)
    for message_number in range(1, 5):
        running.send({"source": "email", "id": f"m-{message_number}"})
    assert running.wait_until_idle()
    settle_all_messages(running, clock, 4)
    assert running.wait_until_idle()
    running.stop()
    stored_state = running.last_execution_result is not None
    assert stored_state
    denials = running._runtime_options["storage_backend"].get_state("policy-desk")["denials"]
    assert denials == ["reply-m-4:three_outbound_messages_per_day:send_denied"]


def test_event_receive_is_recorded_before_the_handler_so_a_provenance_rule_denies_the_send():
    running, clock, delivered = run_desk(UNTRUSTED_PROVENANCE_POLICY)
    running.send({"source": "untrusted_webhook", "id": "w-1", "kind": "form"})
    assert running.wait_until_idle()
    settle_all_messages(running, clock, 1)
    assert running.wait_until_idle()
    running.stop()
    assert delivered == []
    assert running.outbox_dispatcher.denied_message_count == 1


def test_a_trusted_source_is_not_affected_by_the_provenance_rule():
    running, clock, delivered = run_desk(UNTRUSTED_PROVENANCE_POLICY)
    running.send({"source": "email", "id": "e-1"})
    assert running.wait_until_idle()
    settle_all_messages(running, clock, 1)
    running.stop()
    assert [sent["id"] for sent in delivered] == ["reply-e-1"]
