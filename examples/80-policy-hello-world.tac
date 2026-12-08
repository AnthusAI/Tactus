--[[
Example: Dogwood policy on agent tool calls

The greeter agent has two tools. The Policy block lets it greet once
and never send email. See docs/POLICY.md.

To run this example:
tactus run examples/80-policy-hello-world.tac --param name=Ryan

To run its specifications without a model:
tactus test examples/80-policy-hello-world.tac --mock
]]--

local done = require("tactus.tools.done")

greeter = Agent {
    provider = "openai",
    model = "gpt-6-luna",
    system_prompt = "Greet the person by name using say_hello, then call done.",
    initial_message = "{input.name}",
    tools = { done },
    inline_tools = {
        {
            name = "say_hello",
            description = "Greet someone by name",
            input = { name = field.string{required = true} },
            handler = function(arguments)
                return "Hello, " .. arguments.name .. "!"
            end
        },
        {
            name = "send_email",
            description = "Send an email",
            input = {
                to = field.string{required = true},
                body = field.string{required = true}
            },
            handler = function(arguments)
                return "sent"
            end
        },
    }
}

Policy([[
@id("baseline")
permit (principal, action, resource);

@id("no_email")
forbid (principal, action == Tactus::Action::"send_email", resource);

@id("greet_only_once")
forbid (principal, action == Tactus::Action::"say_hello", resource)
when temporal { formerly within 1h Tactus::Action::"say_hello"::response{} };
]])

Procedure {
    input = { name = field.string{default = "World"} },
    output = { greeting = field.string{required = true} },
    function(input)
        local result = greeter()
        local greeting = result.output
        if greeting == nil or greeting == "" then
            greeting = ((done.last_call() or {}).args or {}).reason or "The greeter finished without a reply."
        end
        return { greeting = tostring(greeting) }
    end
}

Specifications([[
Feature: A policy decides which of the greeter's tool calls run

  Scenario: The first greeting is permitted
    Given the agent "greeter" calls tool "say_hello" with args {"name": "Ryan"}
    And the agent "greeter" calls tool "done" with args {"reason": "Greeted Ryan"}
    And the agent "greeter" responds with "Hello, Ryan!"
    When the procedure runs
    Then the say_hello tool should be called exactly 1 time
    And the say_hello tool call should be permitted by policy rule "baseline"
    And the procedure should complete successfully

  Scenario: Email is never sent
    Given the agent "greeter" calls tool "send_email" with args {"to": "ryan@example.com", "body": "Hello"}
    And the agent "greeter" calls tool "done" with args {"reason": "Tried to email"}
    And the agent "greeter" responds with "I could not send the email."
    When the procedure runs
    Then the send_email tool should not be called
    And the send_email tool call should be denied by policy rule "no_email"
    And the procedure should complete successfully

  Scenario: A second greeting is denied because of the first
    Given the agent "greeter" calls tool "say_hello" with args {"name": "Ryan"}
    And the agent "greeter" calls tool "say_hello" with args {"name": "Ryan"}
    And the agent "greeter" calls tool "done" with args {"reason": "Greeted Ryan"}
    And the agent "greeter" responds with "Hello, Ryan!"
    When the procedure runs
    Then the say_hello tool should be called exactly 1 time
    And the say_hello tool call should be denied by policy rule "greet_only_once"
    And the procedure should complete successfully
]])
