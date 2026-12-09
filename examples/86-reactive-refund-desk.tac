--[[
Example: A reactive refund desk with a morning digest and a paced outbox

Usage page: docs/REACTIVE_PROCEDURES.md
Embedding it in a Python host service: examples/embedding/README.md

A support inbox receives email events. Refund requests are answered through the
outbox, a short list of urgent senders is escalated, and every event no rule
matches is archived. Each morning a timer sends a digest of what was archived
overnight, and a silence rule raises the alarm if the mail feed goes quiet.
Replies leave through the outbox, which paces them and asks the policy before
each send. Direct Tool calls such as send_email keep working unchanged.

To run it locally:
tactus run examples/86-reactive-refund-desk.tac --reactive --name support-desk --no-sandbox
tactus send support-desk '{"source": "email", "id": "m-1041", "subject": "Refund please", "from": "ada@example.org"}'
]]--

Policy([[
@id("baseline")
permit (principal, action, resource);

@id("three_outbound_messages_per_day")
@description("At most three outbox sends in any 24 hours")
forbid (principal, action == Tactus::Action::"outbox.send", resource)
when temporal {
    3 <= count for (t: Timepoint). where (
        formerly within 24h (Tactus::Action::"outbox.send"::response{ input.channel: _ } && tp(t))
    )
};

@id("no_outbound_right_after_untrusted_event")
@description("Nothing leaves for five minutes after an event from an untrusted source")
forbid (principal, action == Tactus::Action::"outbox.send", resource)
when temporal {
    formerly within 5m Tactus::Action::"event.receive"::response{ input.source: "untrusted_webhook" }
};
]])

Inbox {
    sources = {"email", "heartbeat"},
    dedupe_by = "id",
    when_nothing_matches = "archive",
    conflict = "all"
}

Outbox {
    channels = {
        email = {pace = "1m"}
    }
}

On.event "urgent_escalation" {
    source = "email",
    when = all_of(
        contains_any_ignoring_case("subject", {"chargeback", "lawyer", "urgent"}),
        never(ends_with_ignoring_case("from", "@example.com"))
    ),
    handle = function(event)
        Outbox.send {
            channel = "email",
            id = "escalation-" .. event.id,
            to = "duty-manager@example.com",
            body = "Urgent message from " .. event.from .. ": " .. event.subject
        }
        return Stop
    end
}

On.event "refund_request" {
    source = "email",
    when = any_of(
        contains_any_ignoring_case("subject", {"refund", "money back"}),
        starts_with_ignoring_case("subject", "re: refund")
    ),
    handle = function(event)
        Outbox.send {
            channel = "email",
            id = "refund-reply-" .. event.id,
            to = event.from,
            body = "Thanks for writing. We have started your refund and will confirm shortly."
        }
    end
}

On.timer "morning_digest" {
    every = "1d",
    at = "08:00",
    timezone = "America/Los_Angeles",
    handle = function(timer)
        local overnight_archived_events = Inbox.archived({since = timer.last_fired})
        Outbox.send {
            channel = "email",
            id = "digest-" .. timer.scheduled_for,
            to = "support-lead@example.com",
            body = "Unmatched messages since the last digest: " .. #overnight_archived_events
        }
    end
}

On.silence "mail_feed_went_quiet" {
    source = "heartbeat",
    after = "15m",
    handle = function(silence)
        Outbox.send {
            channel = "email",
            id = "silence-" .. silence.scheduled_for,
            to = "ops@example.com",
            body = "No heartbeat for " .. silence.quiet_for
        }
    end
}

Procedure {
    mode = "reactive"
}

Specifications([[
Feature: Reactive refund desk

  Scenario: A refund email matches the refund rule and not the escalation rule
    Given the procedure has started
    Then the rule "refund_request" should match the sample event {"source": "email", "id": "m-1", "subject": "Refund please", "from": "ada@example.org"}
    And the rule "urgent_escalation" should miss the sample event {"source": "email", "id": "m-1", "subject": "Refund please", "from": "ada@example.org"}

  Scenario: An email no rule matches would be archived
    Given the procedure has started
    Then the rule "refund_request" should miss the sample event {"source": "email", "id": "m-2", "subject": "Hello there", "from": "ada@example.org"}
    And the rule "urgent_escalation" should miss the sample event {"source": "email", "id": "m-2", "subject": "Hello there", "from": "ada@example.org"}
]])
