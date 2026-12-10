--[[
Example: a reactive support agent made of short runs

Every email, and every tick of a clock, is one short run of this procedure. Runs that
share a session name share State, the agent's conversation history and the policy history,
so a series of short runs behaves like one agent that has been working all day.

Usage page: docs/REACTIVE_AGENTS.md

To handle one event from the command line:
tactus run examples/87-short-run-support-agent.tac --no-sandbox --session support-desk --param kind=email --param id=m-1 --param from=ada@example.org --param subject="Refund please" --param body="Order A100 arrived broken." --param now_epoch=1700000000

Send a second event to the same session and the agent remembers the first:
tactus run examples/87-short-run-support-agent.tac --no-sandbox --session support-desk --param kind=email --param id=m-2 --param from=ada@example.org --param subject="Any news?" --param body="Did you refund my order?" --param now_epoch=1700000300

Send a clock tick, which raises the silence alarm when no email arrived for 15 minutes:
tactus run examples/87-short-run-support-agent.tac --no-sandbox --session support-desk --param kind=tick --param now_epoch=1700003600

To run its specifications without a model:
tactus test examples/87-short-run-support-agent.tac --mock
]]--

local done = require("tactus.tools.done")

local SILENCE_LIMIT_SECONDS = 900
local REMEMBERED_EVENT_COUNT = 200

desk = Agent {
    provider = "openai",
    model = "gpt-6-luna",
    system_prompt = [[You work a support inbox. Customers write about orders.
Refund an order with the refund tool when the customer asks for one. Leave the amount out to
refund the whole order. Then call done with reason set to the exact reply to send to the
customer, written to the customer, in two sentences at most. If the customer asks about an
earlier message, answer from the conversation so far.]],
    tools = { done },
    inline_tools = {
        {
            name = "refund",
            description = "Refund an order",
            input = {
                order_id = field.string{required = true},
                amount = field.number{description = "Leave out to refund the whole order"}
            },
            handler = function(arguments)
                if arguments.amount == nil then
                    return "Refunded the whole of order " .. arguments.order_id
                end
                return "Refunded " .. arguments.amount .. " on order " .. arguments.order_id
            end
        },
    }
}

Policy([[
@id("baseline")
permit (principal, action, resource);

@id("one_refund_per_order_per_day")
@description("An order is refunded at most once in any 24 hours, across every run")
forbid (principal, action == Tactus::Action::"refund", resource)
when temporal {
    formerly within 24h Tactus::Action::"refund"::response{ input.order_id: context.input.order_id }
};
]])

local function remember_event_id(event_id)
    local remembered_event_ids = State.get("remembered_event_ids") or {}
    table.insert(remembered_event_ids, event_id)
    while #remembered_event_ids > REMEMBERED_EVENT_COUNT do
        table.remove(remembered_event_ids, 1)
    end
    State.set("remembered_event_ids", remembered_event_ids)
end

local function event_was_already_handled(event_id)
    local remembered_event_ids = State.get("remembered_event_ids") or {}
    for _, remembered_event_id in ipairs(remembered_event_ids) do
        if remembered_event_id == event_id then
            return true
        end
    end
    return false
end

local function reply_text_from(agent_output)
    if type(agent_output) == "table" then
        return tostring(agent_output.reply_body or Json.encode(agent_output))
    end
    return tostring(agent_output or "")
end

local function handle_email(input)
    if event_was_already_handled(input.id) then
        return { action = "duplicate", reply_to = "", reply_body = "" }
    end
    State.set("last_email_epoch", input.now_epoch)
    State.set("silence_alarm_raised", false)
    State.increment("emails_handled")
    local turn = desk({
        message = "Email " .. input.id .. " from " .. input.from .. "\nSubject: " .. input.subject .. "\n\n" .. input.body
    })
    remember_event_id(input.id)
    local reply_body = ((done.last_call() or {}).args or {}).reason or reply_text_from(turn.output)
    return { action = "replied", reply_to = input.from, reply_body = reply_body }
end

local function handle_tick(input)
    local last_email_epoch = State.get("last_email_epoch")
    local silence_alarm_raised = State.get("silence_alarm_raised")
    if last_email_epoch ~= nil and not silence_alarm_raised
        and input.now_epoch - last_email_epoch >= SILENCE_LIMIT_SECONDS then
        State.set("silence_alarm_raised", true)
        return {
            action = "alarm",
            reply_to = "ops@example.com",
            reply_body = "No email for " .. (input.now_epoch - last_email_epoch) .. " seconds."
        }
    end
    return { action = "idle", reply_to = "", reply_body = "" }
end

Procedure {
    input = {
        kind = field.string{default = "email", description = "email, or tick for a clock tick"},
        id = field.string{default = "", description = "Event id, used to ignore redelivered events"},
        from = field.string{default = ""},
        subject = field.string{default = ""},
        body = field.string{default = ""},
        now_epoch = field.number{required = true, description = "The host's clock in seconds, so a run never reads the time itself"}
    },
    output = {
        action = field.string{required = true},
        reply_to = field.string{required = true},
        reply_body = field.string{required = true}
    },
    function(input)
        if input.kind == "tick" then
            return handle_tick(input)
        end
        return handle_email(input)
    end
}

Specifications([[
Feature: A support agent made of short runs

  Scenario: An email is answered
    Given the input kind is "email"
    And the input id is "m-1"
    And the input from is "ada@example.org"
    And the input subject is "Refund please"
    And the input body is "Order A100 arrived broken."
    And the input now_epoch is 1700000000
    And the agent "desk" calls tool "done" with args {"reason": "Your refund is on its way."}
    And the agent "desk" responds with "Your refund is on its way."
    When the procedure runs
    Then the procedure should complete successfully
    And the output action should be replied
    And the state emails_handled should be 1

  Scenario: A tick with no earlier email does nothing
    Given the input kind is "tick"
    And the input now_epoch is 1700003600
    When the procedure runs
    Then the procedure should complete successfully
    And the output action should be idle
]])
