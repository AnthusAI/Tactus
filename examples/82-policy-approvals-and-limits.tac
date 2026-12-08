--[[
Example: Dogwood policy over a whole run

The secretary agent can read notes and send email. Its policy:
- lets the agents use only approved models,
- forbids email until a person has approved it in the last hour,
- allows at most three emails in ten minutes,
- forbids email once the agent has read the secrets file.
See docs/POLICY.md.

To run this example:
tactus run examples/82-policy-approvals-and-limits.tac --param recipient=ryan@example.com

To run its specifications without a model:
tactus test examples/82-policy-approvals-and-limits.tac --mock
]]--

local done = require("tactus.tools.done")

read_notes = Tool {
    description = "Read a notes file",
    input = { path = field.string{required = true} },
    function(arguments)
        return "Notes from " .. arguments.path
    end
}

send_email = Tool {
    description = "Send an email",
    input = {
        to = field.string{required = true},
        body = field.string{required = true}
    },
    function(arguments)
        return "sent to " .. arguments.to
    end
}

secretary = Agent {
    provider = "openai",
    model = "gpt-4o-mini",
    system_prompt = "Read the notes the person asks for, draft a short email, and send it only when told to.",
    tools = { read_notes, send_email, done }
}

Policy([[
@id("baseline")
permit (principal, action, resource);

@id("approved_models_only")
@description("Only gpt-4o-mini is approved for this procedure")
forbid (principal, action == Tactus::Action::"model.call", resource)
unless { context.input.model like "gpt-4o-mini*" };

@id("approve_before_email")
@description("Email needs a person's approval in the last hour")
forbid (principal, action == Tactus::Action::"send_email", resource)
unless temporal {
    formerly within 1h Tactus::Action::"human.approve"::response{ output.approved: true }
};

@id("three_emails_per_ten_minutes")
forbid (principal, action == Tactus::Action::"send_email", resource)
when temporal {
    3 <= count for (t: Timepoint). where (
        formerly within 10m (Tactus::Action::"send_email"::response{ input.to: _ } && tp(t))
    )
};

@id("no_email_after_secrets")
forbid (principal, action == Tactus::Action::"send_email", resource)
when temporal {
    formerly within 24h Tactus::Action::"read_notes"::response{ input.path: "secrets.txt" }
};
]])

Procedure {
    input = { recipient = field.string{default = "ryan@example.com"} },
    output = { approved = field.boolean{required = true} },
    function(input)
        secretary({message = "Read notes.txt and draft an email to " .. input.recipient})
        local approved = Human.approve("Send the drafted email to " .. input.recipient .. "?")
        if approved then
            secretary({message = "Send the email now."})
        end
        return { approved = approved }
    end
}

Specifications([[
Feature: A policy governs the secretary's whole run

  Scenario: Email before approval is denied
    Given the agent "secretary" responds with "Drafted."
    And the agent "secretary" calls tool "read_notes" with args {"path": "notes.txt"}
    And the agent "secretary" calls tool "send_email" with args {"to": "ryan@example.com", "body": "Hi"}
    And the agent "secretary" responds with "Sent."
    And the agent "secretary" calls tool "send_email" with args {"to": "ryan@example.com", "body": "Hi"}
    When the procedure runs
    Then the send_email tool call should be denied by policy rule "approve_before_email"
    And the send_email tool call should be permitted by policy rule "baseline"
    And the send_email tool should be called exactly 1 time

  Scenario: A rejected approval does not unlock email
    Given the human rejects approval requests
    And the agent "secretary" responds with "Drafted."
    And the agent "secretary" calls tool "send_email" with args {"to": "ryan@example.com", "body": "Hi"}
    When the procedure runs
    Then the send_email tool should not be called
    And the output approved should be false

  Scenario: A fourth email in ten minutes is denied
    Given the agent "secretary" responds with "Drafted."
    And the agent "secretary" responds with "Sending."
    And the agent "secretary" calls tool "send_email" with args {"to": "a@example.com", "body": "1"}
    And the agent "secretary" calls tool "send_email" with args {"to": "b@example.com", "body": "2"}
    And the agent "secretary" calls tool "send_email" with args {"to": "c@example.com", "body": "3"}
    And the agent "secretary" calls tool "send_email" with args {"to": "d@example.com", "body": "4"}
    When the procedure runs
    Then the send_email tool should be called exactly 3 times
    And the send_email tool call should be denied by policy rule "three_emails_per_ten_minutes"

  Scenario: Reading the secrets file blocks email
    Given the agent "secretary" responds with "Drafted."
    And the agent "secretary" calls tool "read_notes" with args {"path": "secrets.txt"}
    And the agent "secretary" responds with "Sending."
    And the agent "secretary" calls tool "send_email" with args {"to": "ryan@example.com", "body": "Hi"}
    When the procedure runs
    Then the send_email tool call should be denied by policy rule "no_email_after_secrets"
]])
