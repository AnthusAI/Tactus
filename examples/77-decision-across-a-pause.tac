--[[
A decision call is one checkpoint. When a run pauses for a person and later
resumes, the saved answers are returned and the provider is not asked again.
The mock would answer 0.99 on a second ask, so the verdict staying "unsure"
after the resume shows the saved answer was used.
]]

reply_check = Decision {
    provider = "openai",
    model = "gpt-6-luna",
    questions = {
        safe_to_send = question.yes_no { "The reply is safe to send.", yes_above = 0.85, no_below = 0.3 },
    }
}

Mocks {
    reply_check = { temporal = { { safe_to_send = 0.6 }, { safe_to_send = 0.99 } } }
}

Procedure {
    input = { draft_reply = field.string{default = "Thanks."} },
    output = { verdict = field.string{required = true}, approved = field.boolean{required = true} },
    function(input)
        local answers = reply_check(input.draft_reply)
        local approved = true
        if answers.safe_to_send.verdict == "unsure" then
            approved = Human.approve({ message = "Send this reply?" })
        end
        return { verdict = answers.safe_to_send.verdict, approved = approved }
    end
}

Specification([[
Feature: A decision's answers survive a pause
  Scenario: The saved answer is replayed after the person answers
    Given the human answers approval requests only after the procedure resumes
    And the procedure has started
    When the procedure runs
    Then the procedure should be waiting for a person
    When the procedure resumes
    Then the procedure should complete successfully
    And the output verdict should be "unsure"
    And the output approved should be true
]])
