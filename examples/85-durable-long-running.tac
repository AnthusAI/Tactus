--[[
Example: A long-running procedure that is safe to pause

A researcher drafts a release announcement, a person approves it (with a
timeout), the procedure waits out a cooling-off period, and then the announcement
is finalized. Nothing here is specific to any host: the same file runs from the
command line, from a worker, or as an AWS Lambda durable function. See
docs/DURABLE_LAMBDA.md.

To run this example:
tactus run examples/85-durable-long-running.tac

To run its specifications without a model:
tactus test examples/85-durable-long-running.tac --mock
]]--

drafter = Agent {
    provider = "openai",
    model = "gpt-6-luna",
    system_prompt = "You write short, factual release announcements. Reply with only the announcement text.",
    output = {
        announcement = field.string{required = true}
    },
}

Procedure {
    input = {
        topic = field.string{required = true, description = "What the announcement is about"},
        cooling_off_until = field.string{
            default = "2030-01-01T00:00:00Z",
            description = "ISO-8601 UTC time before which the announcement must not be finalized"
        }
    },
    output = {
        approved = field.boolean{required = true},
        announcement = field.string{required = true}
    },
    function(input)
        local draft_turn = drafter({message = "Draft a two sentence announcement about: " .. input.topic})
        local draft_output = draft_turn.output
        local draft
        if type(draft_output) == "table" then
            draft = tostring(draft_output.announcement)
        else
            draft = tostring(draft_output)
        end

        local approved = Human.approve({
            message = "Publish this announcement? " .. draft,
            timeout = 86400,
            default = false
        })

        if not approved then
            return { approved = false, announcement = "" }
        end

        Procedure.defer({
            key = "cooling-off",
            resume_at = input.cooling_off_until,
            reason = "wait out the cooling-off period before publishing"
        })

        return { approved = true, announcement = draft }
    end
}

Specifications([[
Feature: A long-running procedure that pauses for a person and for time

  Scenario: The procedure pauses for approval and finishes after it resumes
    Given the input topic is "the 2.0 release"
    And the input cooling_off_until is "2000-01-01T00:00:00Z"
    And the human answers approval requests only after the procedure resumes
    And the agent "drafter" responds to "Draft a two sentence announcement about: the 2.0 release" with "Version 2.0 is out. It is faster."
    When the procedure runs
    Then the procedure should be waiting for a person
    When the procedure resumes
    Then the procedure should complete successfully
    And the output approved should be true
    And the output announcement should be "Version 2.0 is out. It is faster."

  Scenario: A rejection publishes nothing and never reaches the timed wait
    Given the input topic is "the 2.0 release"
    And the human rejects approval requests
    And the agent "drafter" responds to "Draft a two sentence announcement about: the 2.0 release" with "Version 2.0 is out. It is faster."
    When the procedure runs
    Then the procedure should complete successfully
    And the output approved should be false
    And the output announcement should be ""
]])
