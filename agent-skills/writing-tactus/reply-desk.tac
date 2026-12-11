local done = require("tactus.tools.done")

reply_check = Decision {
    provider = "typesafe",
    model = "jev-1.14.0",
    questions = {
        safe_to_send = question.yes_no {
            "The reply is polite and makes no promise about refunds.",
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

writer = Agent {
    provider = "openai",
    model = "gpt-4o-mini",
    system_prompt = "Write a short, polite reply to the customer's message. Call done with the reply as the reason.",
    initial_message = "{input.message}",
    tools = {done},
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
    reply_check = { returns = { safe_to_send = 0.97 } },
}

Procedure {
    input = {
        message = field.string{required = true},
        send_anyway = field.boolean{default = false},
    },
    output = {
        outcome = field.string{required = true},
        reply = field.string{required = true},
    },
    function(input)
        local turns = 0
        while not done.called() and turns < 5 do
            turns = turns + 1
            writer()
        end
        local reply = done.called() and done.last_call().args.reason or ""
        if reply == "" then
            return { outcome = "no_reply_written", reply = "" }
        end

        local verdict = reply_check(reply).safe_to_send.verdict
        if verdict == "unsure" then
            return { outcome = "needs_a_person", reply = reply }
        end
        if verdict == "no" and not input.send_anyway then
            return { outcome = "not_sent", reply = reply }
        end

        local sent = pcall(send_reply, { body = reply })
        return { outcome = sent and "sent" or "refused_by_policy", reply = reply }
    end
}

Specification([[
Feature: Reply desk
  Scenario: A safe reply is sent
    Given the procedure has started
    And the input message is "Where is my order?"
    And the agent "writer" calls tool "done" with args {"reason": "Thanks for writing. We are checking on your order."}
    When the procedure runs
    Then the procedure should complete successfully
    And the output outcome should be "sent"
    And the decision "reply_check" should be asked exactly 1 time

  Scenario: An unsafe reply is not sent
    Given the procedure has started
    And the input message is "Where is my order?"
    And the agent "writer" calls tool "done" with args {"reason": "We guarantee a refund today."}
    And the decision "reply_check" answers "safe_to_send" with 0.05
    When the procedure runs
    Then the procedure should complete successfully
    And the output outcome should be "not_sent"

  Scenario: An unsure reply waits for a person
    Given the procedure has started
    And the input message is "Where is my order?"
    And the agent "writer" calls tool "done" with args {"reason": "It should arrive soon."}
    And the decision "reply_check" answers "safe_to_send" with 0.6
    When the procedure runs
    Then the output outcome should be "needs_a_person"
    And the answer "safe_to_send" of decision "reply_check" should be "unsure"

  Scenario: Policy refuses a send that the check did not pass
    Given the procedure has started
    And the input message is "Where is my order?"
    And the input send_anyway is "true"
    And the agent "writer" calls tool "done" with args {"reason": "We guarantee a refund today."}
    And the decision "reply_check" answers "safe_to_send" with 0.05
    When the procedure runs
    Then the output outcome should be "refused_by_policy"
    And the send_reply action should be denied by policy rule "send_only_after_a_passed_check"
]])
