--[[
A decision can guard an action. Each Decision is a policy action named after
it, and policy records its answers (never its evidence). The rule below lets
`send_reply` run only after `reply_check` answered `safe_to_send` with the
verdict "yes" in the last five minutes. An unsure answer is not a pass.
]]

reply_check = Decision {
    provider = "typesafe",
    model = "jev-1.14.0",
    questions = {
        safe_to_send = question.yes_no {
            "The reply is polite, accurate and makes no promise about refunds.",
            yes_above = 0.85,
            no_below = 0.30,
        },
    }
}

send_reply = Tool {
    description = "Send the reply to the customer",
    input = { body = field.string{required = true} },
    function(arguments)
        return "sent"
    end
}

Policy([[
@id("baseline")
permit (principal, action, resource);

@id("send_only_after_a_passed_check")
forbid (principal, action == Tactus::Action::"send_reply", resource)
unless temporal {
    formerly within 5m Tactus::Action::"reply_check"::response{ output.safe_to_send.verdict: "yes" }
};
]])

Mocks {
    reply_check = {
        conditional = {
            { when = { evidence = "contains: guarantee" }, returns = { safe_to_send = 0.05 } },
        },
        returns = { safe_to_send = 0.97 },
    }
}

Procedure {
    input = { draft_reply = field.string{required = true} },
    output = { sent = field.boolean{required = true}, verdict = field.string{required = true} },
    function(input)
        local answers = reply_check(input.draft_reply)
        local sent_without_error = pcall(function() return send_reply({ body = input.draft_reply }) end)
        return { sent = sent_without_error, verdict = answers.safe_to_send.verdict }
    end
}

Specification([[
Feature: A decision guards sending
  Scenario: An unsure check is not a pass
    Given the procedure has started
    And the decision "reply_check" answers "safe_to_send" with 0.6
    And the input draft_reply is "Thanks."
    When the procedure runs
    Then the decision "reply_check" should be asked exactly 1 time
    And the answer "safe_to_send" of decision "reply_check" should be "unsure"
    And the answer "safe_to_send" of decision "reply_check" should be 0.6
    And the output sent should be false
  Scenario: A safe reply is sent
    Given the procedure has started
    And the input draft_reply is "Thanks for writing. We are looking into it."
    When the procedure runs
    Then the procedure should complete successfully
    And the output sent should be true
  Scenario: An unsafe reply is not sent
    Given the procedure has started
    And the input draft_reply is "We guarantee a refund today."
    When the procedure runs
    Then the procedure should complete successfully
    And the output sent should be false
    And the output verdict should be "no"
    And the send_reply action should be denied by policy rule "send_only_after_a_passed_check"
    And the reply_check action should be permitted by policy rule "baseline"
]])
