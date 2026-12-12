--[[
Questions can be added when the decision is called, for checks that are only
known at run time. Evidence can be a table of named parts, and question text
can use {input.*} and {state.*} values.
]]

compliance = Decision {
    provider = "openai",
    model = "gpt-6-luna",
    questions = {
        tone = question.score {
            "How professional is this reply to {input.customer_name}?",
            levels = { "careless", "acceptable", "professional" },
            unsure_below = 0.5,
        },
    }
}

Mocks {
    compliance = {
        conditional = {
            {
                when = { evidence = "contains: guarantee" },
                returns = { tone = "professional", promises_refund = 0.96, names_a_date = 0.1 },
            },
        },
        returns = {
            tone = { score = 1.4, confidence = 0.2 },
            promises_refund = 0.02,
            names_a_date = 0.03,
        },
    }
}

Procedure {
    input = {
        reply = field.string{required = true},
        customer_name = field.string{default = "Ryan"},
    },
    output = {
        tone = field.string{required = true},
        tone_verdict = field.string{required = true},
        broken_rules = field.number{required = true},
        questions_asked = field.number{required = true},
    },
    function(input)
        local rules_for_this_customer = {
            promises_refund = question.yes_no { "The reply promises a refund.", yes_above = 0.5 },
            names_a_date = question.yes_no { "The reply commits to a date.", yes_above = 0.5 },
        }

        local answers = compliance(
            { reply = input.reply, open_orders = { 1041, 1077 } },
            { questions = rules_for_this_customer }
        )

        local broken_rules = 0
        for rule_name, _ in pairs(rules_for_this_customer) do
            if answers[rule_name].verdict == "yes" then
                broken_rules = broken_rules + 1
            end
        end

        return {
            tone = answers.tone.level,
            tone_verdict = answers.tone.verdict,
            broken_rules = broken_rules,
            questions_asked = compliance.last_call().question_count,
        }
    end
}

Specification([[
Feature: Questions added at call time
  Scenario: A plain reply breaks no rule
    Given the procedure has started
    And the input reply is "Thanks for writing. We are looking into it."
    When the procedure runs
    Then the procedure should complete successfully
    And the output broken_rules should be 0
    And the output questions_asked should be 3
    And the output tone should be "acceptable"
    And the output tone_verdict should be "unsure"

  Scenario: A promise is caught by a run-time question
    Given the procedure has started
    And the input reply is "We guarantee a refund."
    When the procedure runs
    Then the procedure should complete successfully
    And the output broken_rules should be 1
    And the output tone should be "professional"
]])
