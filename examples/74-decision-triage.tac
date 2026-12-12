--[[
A decision model answers closed questions about evidence with calibrated
numbers. One call sends the message and all three questions, and returns one
answer per question. The same block runs on OpenAI Decisions by changing
`provider` and `model`.
]]

triage = Decision {
    provider = "typesafe",
    model = "jev-1.14.0",

    questions = {
        wants_refund = question.yes_no {
            "The customer is asking for a refund.",
            yes_above = 0.7,
            no_below = 0.3,
        },

        queue = question.choice {
            "Which queue should handle this message?",
            options = {
                billing = "Charges, refunds and invoices",
                technical = "The product is not working",
                sales = "Buying, upgrading or pricing",
            }
        },

        urgency = question.score {
            "How urgent is this message from {input.customer_name}?",
            levels = {
                "low",
                "medium",
                { high = "Threatens to leave or names a deadline" },
            }
        },
    }
}

Mocks {
    triage = {
        returns = {
            wants_refund = 0.93,
            queue = "billing",
            urgency = "high",
        }
    }
}

Procedure {
    input = {
        message = field.string{required = true},
        customer_name = field.string{default = "Ryan"},
    },
    output = {
        queue = field.string{required = true},
        refund_requested = field.boolean{required = true},
        urgent = field.boolean{required = true},
        model = field.string{required = true},
    },
    function(input)
        local answers = triage(input.message)
        local last_call = triage.last_call()

        return {
            queue = answers.queue.choice,
            refund_requested = answers.wants_refund.verdict == "yes",
            urgent = answers.urgency.level == "high",
            model = last_call.model,
        }
    end
}

Specification([[
Feature: Triage with a decision
  Scenario: A refund request goes to billing
    Given the procedure has started
    And the input message is "I was charged twice"
    When the procedure runs
    Then the procedure should complete successfully
    And the output queue should be "billing"
    And the output refund_requested should be true
    And the output urgent should be true
    And the decision "triage" should be asked exactly 1 time

  Scenario: A scenario can give its own answers
    Given the procedure has started
    And the decision "triage" answers "queue" with "technical"
    And the decision "triage" answers "wants_refund" with 0.5
    And the input message is "The app crashes when I open it"
    When the procedure runs
    Then the procedure should complete successfully
    And the output queue should be "technical"
    And the output refund_requested should be false
    And the answer "wants_refund" of decision "triage" should be "unsure"
]])
