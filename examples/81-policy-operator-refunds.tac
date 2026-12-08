--[[
Example: an operator policy alongside the author's Policy block

The author lets the support agent refund each order once. The operator,
in examples/policies/refund-limits.dw, caps every refund at 100. A refund
runs only when both policies allow it. See docs/POLICY.md#operator-policy.

To run this example under the operator policy:
tactus run examples/81-policy-operator-refunds.tac --policy examples/policies/refund-limits.dw --param order_id=A100 --param amount=5000

To run its specifications without a model:
tactus test examples/81-policy-operator-refunds.tac --mock
]]--

local done = require("tactus.tools.done")

support = Agent {
    provider = "openai",
    model = "gpt-6-luna",
    system_prompt = "Refund the order for the amount the customer asks, using refund, then call done.",
    initial_message = "Please refund {input.amount} on order {input.order_id}.",
    tools = { done },
    inline_tools = {
        {
            name = "refund",
            description = "Refund an order",
            input = {
                order_id = field.string{required = true},
                amount = field.number{required = true}
            },
            handler = function(arguments)
                return "Refunded " .. arguments.amount .. " on order " .. arguments.order_id
            end
        },
    }
}

Policy([[
@id("baseline")
permit (principal, action, resource);

@id("one_refund_per_order")
forbid (principal, action == Tactus::Action::"refund", resource)
when temporal {
    formerly within 24h Tactus::Action::"refund"::response{ input.order_id: context.input.order_id }
};
]])

Procedure {
    input = {
        order_id = field.string{default = "A100"},
        amount = field.number{default = 50}
    },
    output = { summary = field.string{required = true} },
    function(input)
        local result = support()
        local summary = result.output
        if summary == nil or summary == "" then
            summary = ((done.last_call() or {}).args or {}).reason or "The support agent finished without a reply."
        end
        return { summary = tostring(summary) }
    end
}

Specifications([[
Feature: A refund runs only when the author's and the operator's policies both allow it

  Scenario: The operator's cap denies a refund the author permits
    Given the operator policy "policies/refund-limits.dw"
    And the agent "support" calls tool "refund" with args {"order_id": "A100", "amount": 5000}
    And the agent "support" calls tool "done" with args {"reason": "Refund was refused"}
    And the agent "support" responds with "I could not refund that amount."
    When the procedure runs
    Then the refund tool should not be called
    And the refund tool call should be denied by operator policy rule "refund_cap"
    And the procedure should complete successfully

  Scenario: A refund both policies allow runs
    Given the operator policy "policies/refund-limits.dw"
    And the agent "support" calls tool "refund" with args {"order_id": "A100", "amount": 50}
    And the agent "support" calls tool "done" with args {"reason": "Refunded"}
    And the agent "support" responds with "Refunded 50 on order A100."
    When the procedure runs
    Then the refund tool should be called exactly 1 time
    And the refund tool call should be permitted by operator policy rule "baseline"
    And the refund tool call should be permitted by author policy rule "baseline"
    And the procedure should complete successfully

  Scenario: The author's rule denies a second refund the operator permits
    Given the operator policy "policies/refund-limits.dw"
    And the agent "support" calls tool "refund" with args {"order_id": "A100", "amount": 50}
    And the agent "support" calls tool "refund" with args {"order_id": "A100", "amount": 50}
    And the agent "support" calls tool "done" with args {"reason": "Refunded once"}
    And the agent "support" responds with "Refunded 50 on order A100."
    When the procedure runs
    Then the refund tool should be called exactly 1 time
    And the refund tool call should be denied by author policy rule "one_refund_per_order"
    And the procedure should complete successfully

  Scenario: Without an operator policy, only the author's rules apply
    Given the agent "support" calls tool "refund" with args {"order_id": "A100", "amount": 5000}
    And the agent "support" calls tool "done" with args {"reason": "Refunded"}
    And the agent "support" responds with "Refunded 5000 on order A100."
    When the procedure runs
    Then the refund tool should be called exactly 1 time
    And the procedure should complete successfully
]])
