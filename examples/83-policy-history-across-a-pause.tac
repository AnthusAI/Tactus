--[[
Example: Dogwood policy history across a pause

The secretary sends two emails, then the procedure asks a person whether to
send the rest and pauses until they answer. The daily limit of three emails
still counts the two sent before the pause, even when the run resumes hours
later in another process. See "Pausing and resuming" in docs/POLICY.md.

To run this example:
tactus run examples/83-policy-history-across-a-pause.tac

To run its specifications without a model:
tactus test examples/83-policy-history-across-a-pause.tac --mock
]]--

local done = require("tactus.tools.done")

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
    model = "gpt-6-luna",
    system_prompt = "Send the emails you are asked to send with send_email, then call done.",
    tools = { send_email, done },
}

Policy([[
@id("baseline")
permit (principal, action, resource);

@id("three_emails_per_day")
@description("At most three emails a day")
forbid (principal, action == Tactus::Action::"send_email", resource)
when temporal {
    3 <= count for (t: Timepoint). where (
        formerly within 24h (Tactus::Action::"send_email"::response{ input.to: _ } && tp(t))
    )
};
]])

Procedure {
    output = { approved = field.boolean{required = true} },
    function(input)
        secretary({message = "Email a@example.com and b@example.com to say the report is ready."})
        local approved = Human.approve("Send the remaining emails?")
        if approved then
            secretary({message = "Now email c@example.com and d@example.com to say the report is ready."})
        end
        return { approved = approved }
    end
}

Specifications([[
Feature: Policy history survives a pause

  Scenario: The daily limit counts emails sent before the pause
    Given the human answers approval requests only after the procedure resumes
    And the agent "secretary" responds to "Email a@example.com and b@example.com to say the report is ready." with "Sent two."
    And the agent "secretary" calls tool "send_email" with args {"to": "a@example.com", "body": "1"}
    And the agent "secretary" calls tool "send_email" with args {"to": "b@example.com", "body": "2"}
    And the agent "secretary" responds to "Now email c@example.com and d@example.com to say the report is ready." with "Sent the rest."
    And the agent "secretary" calls tool "send_email" with args {"to": "c@example.com", "body": "3"}
    And the agent "secretary" calls tool "send_email" with args {"to": "d@example.com", "body": "4"}
    When the procedure runs
    Then the procedure should be waiting for a person
    When the procedure resumes
    Then the procedure should complete successfully
    And the send_email tool call should be permitted by policy rule "baseline"
    And the send_email tool call should be denied by policy rule "three_emails_per_day"

  Scenario: A rejection after the pause sends nothing more
    Given the human answers approval requests only after the procedure resumes
    And the human rejects approval requests
    And the agent "secretary" responds to "Email a@example.com and b@example.com to say the report is ready." with "Sent two."
    And the agent "secretary" calls tool "send_email" with args {"to": "a@example.com", "body": "1"}
    When the procedure runs
    Then the procedure should be waiting for a person
    When the procedure resumes
    Then the procedure should complete successfully
    And the output approved should be false
]])
