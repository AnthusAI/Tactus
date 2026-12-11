---
name: writing-tactus
description: Write, check and test Tactus procedures (.tac files): agents, tools, decisions, policy, human approval and specifications. Use when asked to create or change a Tactus procedure or to explain Tactus syntax.
---

# Writing Tactus

Tactus is a small language (Lua syntax) for agent procedures. One `.tac` file holds the agents, tools, decisions, policy, orchestration and tests. The runtime checkpoints every model call, tool call and human answer, so a run can pause and resume.

## How to work

1. Read the nearest existing `.tac` file and copy its conventions.
2. Write the procedure with its `Mocks` and `Specification` in the same file.
3. Run `tactus validate file.tac`. It checks the declarations: misspelled blocks and fields, bad values. It does not check mocks, step wording or policy rules.
4. If the file has a `Policy`, run `tactus policy validate file.tac`. It catches a rule that names an action or field that does not exist.
5. Run `tactus test file.tac --mock`. This needs no keys and never contacts a provider. Every agent and decision the scenarios reach needs a mock; a person approves by default.
6. Only then run it for real: `tactus run file.tac --param name=value`. Add `--no-sandbox` when Docker is not available. A file that declares mocks uses them in `tactus run` too; pass `--real-all` (or `--real <name>`) to reach real providers.

Do not guess syntax. If a construct is not on this page, look it up in the references at the end before using it.

## The shape of a file

`reply-desk.tac` next to this file is a complete, tested example with every part below. Read it before writing your own.

```lua
local done = require("tactus.tools.done")

writer = Agent {
    provider = "openai",
    model = "gpt-4o-mini",
    system_prompt = "Write a short, polite reply. Call done with the reply as the reason.",
    initial_message = "{input.message}",
    tools = {done},
}

Procedure {
    input = { message = field.string{required = true} },
    output = { reply = field.string{required = true} },
    function(input)
        local turns = 0
        while not done.called() and turns < 5 do
            turns = turns + 1
            writer()
        end
        return { reply = done.called() and done.last_call().args.reason or "" }
    end
}

Specification([[
Feature: Reply
  Scenario: The agent writes a reply
    Given the procedure has started
    And the input message is "Where is my order?"
    And the agent "writer" calls tool "done" with args {"reason": "We are checking."}
    When the procedure runs
    Then the procedure should complete successfully
    And the output reply should be "We are checking."
]])
```

Rules that models most often get wrong:

- Blocks are assigned to a name: `writer = Agent { ... }`, `send_reply = Tool { ... }`, `triage = Decision { ... }`. The name on the left is what mocks, specifications and policy refer to.
- Agents, tools and decisions are called like functions: `writer()`, `send_reply({ body = text })`, `triage(evidence)`. There is no `.run()`, `.turn()` or `.ask()`.
- The done tool is `require("tactus.tools.done")`. An agent loop always has a turn limit.
- Inputs and outputs use `field.string{...}`, `field.number{...}`, `field.boolean{...}` with `required` or `default`.
- Keep control flow in procedure code. Use an agent only for the step that needs a model.
- Never put keys in a `.tac` file. Keys come from the environment or `.tactus/config.yml`.

## Tools

```lua
send_reply = Tool {
    description = "Send the reply to the customer",
    input = { body = field.string{required = true} },
    function(arguments)
        return "sent"
    end
}
```

Give a tool to an agent with `tools = {send_reply, done}`, or call it from procedure code. Check calls with `send_reply.called()` and `send_reply.last_call().args`.

## Decisions

Use a `Decision` when you need a yes or no, a category or a rating with a number you can put a threshold on. It asks a decision model (Typesafe's Jev or OpenAI Decisions) closed questions and returns calibrated answers. It does not write text.

```lua
triage = Decision {
    provider = "typesafe",              -- or "openai" with model = "gpt-6-luna"
    model = "jev-1.14.0",
    questions = {
        wants_refund = question.yes_no { "The customer is asking for a refund.", yes_above = 0.7, no_below = 0.3 },
        queue = question.choice { "Which queue?", options = { billing = "Charges and refunds", technical = true } },
        urgency = question.score { "How urgent?", levels = { "low", "medium", "high" }, unsure_below = 0.5 },
    }
}

local answers = triage(input.message)
answers.wants_refund.probability    -- 0 to 1
answers.wants_refund.verdict        -- "yes", "no" or "unsure"
answers.queue.choice                -- an option name
answers.urgency.level               -- a level name; .score is 0-based
```

- The first value of a question builder is the instruction.
- `levels` is an ordered list, lowest first.
- `verdict` exists only when the question declares a threshold (`yes_above`/`no_below`, or `unsure_below`). Always handle `"unsure"`, usually by asking a person.
- Evidence is a string, a table of named parts, or a list of `{ role = ..., content = ... }` messages.
- `question.box` and images are not available.
- Mock every question: `Mocks { triage = { returns = { wants_refund = 0.9, queue = "billing", urgency = "high" } } }`.

## People

```lua
local approved = Human.approve({ message = "Send this reply?", artifact = reply })
```

The run suspends here and resumes at the same line when the person answers. Work done before the pause is not repeated. In a scenario, set the answer with `Given the human approves approval requests` or `Given the human rejects approval requests`.

## Policy

Policy is the place for limits that must hold whatever the agent or the code does. Rules are written in Dogwood (Cedar syntax with conditions over the run's history). Always name rules with `@id`.

```lua
Policy([[
@id("baseline")
permit (principal, action, resource);

@id("send_only_after_a_passed_check")
forbid (principal, action == Tactus::Action::"send_reply", resource)
unless temporal {
    formerly within 5m Tactus::Action::"reply_check"::response{ output.safe_to_send.verdict: "yes" }
};
]])
```

Each tool and each decision is an action named after it: `Tactus::Action::"send_reply"`. A person's approval is the action `"human.approve"`, recorded with `output.approved`. Every temporal condition needs a `within` window. For anything beyond these shapes, read `docs/POLICY.md`.

A call that policy refuses raises an error. When the procedure should carry on, wrap it: `local sent = pcall(send_reply, { body = reply })`.

Check a policy with `tactus policy validate file.tac`, and list the actions it can name with `tactus policy schema file.tac`.

## Mocks and specifications

```lua
Mocks {
    reply_check = { returns = { safe_to_send = 0.97 } },
}
```

Useful steps:

```gherkin
Given the procedure has started
And the input message is "Where is my order?"
And the agent "writer" responds with "Hello"
And the agent "writer" calls tool "done" with args {"reason": "Hello"}
And the decision "reply_check" answers "safe_to_send" with 0.6
And the decision "triage" answers "queue" with "billing"
And the human rejects approval requests
When the procedure runs
Then the procedure should complete successfully
And the output outcome should be "sent"
And the output reply should exist
And the done tool should be called
And the send_reply tool should not be called
And the decision "reply_check" should be asked exactly 1 time
And the answer "safe_to_send" of decision "reply_check" should be "unsure"
And the send_reply action should be denied by policy rule "send_only_after_a_passed_check"
```

A scenario's decision answers override the `Mocks` block question by question. `tactus test file.tac --mock --debug` prints every step pattern the runner knows; use it instead of guessing wording.

Specifications test the procedure's logic around mocked answers. They do not test how good a model's answers are.

## Before you say it works

- `tactus validate` reports no errors.
- `tactus test --mock` passes, with a scenario for each branch, including the "unsure" and denied branches.
- You have said plainly whether you ran it against real providers. A mocked run is not a real run: `last_call().model == "mock"` is the tell for a decision.

## References

In the Tactus repository (https://github.com/AnthusAI/Tactus):

- `llms.txt`: canonical patterns for models, decisions and agents
- `SPECIFICATION.md`: the language reference
- `docs/DECISIONS.md`, `docs/POLICY.md`, `docs/BDD_TESTING.md`, `docs/TOOLS.md`, `docs/CONFIGURATION.md`
- `docs/WHEN_TO_USE_TACTUS.md`: when Tactus fits and when it does not
- `examples/`: runnable programs, each with a specification

Tutorial examples: https://github.com/AnthusAI/Tactus-examples
