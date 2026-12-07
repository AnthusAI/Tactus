# Policy

> **Preview.** The `Policy` block is a preview until policy covers model calls, MCP tools, sub-procedures and human interactions in a later release. Write the baseline permit shown below and your policy will keep working when that coverage arrives.

A policy is a set of rules, written in [Dogwood](https://github.com/dogwood-policy/dogwood), that decides which actions an agent may take. You write it inside the procedure file, next to the agents it governs. The Tactus runtime checks every tool call an agent makes against the policy before the tool runs.

**Policy governs what agents do.** When an agent asks to call a tool, the runtime asks the policy first. If the policy allows it, the tool runs. If the policy denies it, the tool does not run, the agent is told which rule denied it, and the run carries on so the agent can choose something else.

This works the same way whether the procedure runs in the Docker sandbox or directly on the host, because the check happens inside the Tactus runtime, not in the container.

## Hello world

This procedure has a greeter agent with two tools. Its policy lets it greet once and never send email. The full file, with its specifications, is [`examples/80-policy-hello-world.tac`](../examples/80-policy-hello-world.tac).

```lua
local done = require("tactus.tools.done")

greeter = Agent {
    provider = "openai",
    model = "gpt-4o-mini",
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
        return { greeting = tostring(result.output) }
    end
}
```

Run it:

```bash
tactus run examples/80-policy-hello-world.tac --param name=Ryan
```

Everything outside `Policy([[...]])` is ordinary Tactus. The text inside is plain Dogwood, carried as a Lua long string the same way `Specification([[...]])` carries Gherkin. Lua never interprets it. The runtime hands it to Dogwood when the procedure loads.

### Reading the three rules

- **`baseline`** permits everything. A policy denies any action it does not permit, so without this rule the agent could not even call `done`. Start every policy with it, then add `forbid` rules for what you want to stop.
- **`no_email`** forbids one tool outright. A `forbid` always beats a `permit`, so `baseline` does not undo it.
- **`greet_only_once`** looks back in time. It forbids `say_hello` if a `say_hello` call has already returned in the last hour of this run.

### What happens when the agent misbehaves

Suppose the model calls `say_hello`, then `send_email`, then `say_hello` again:

| Agent asks for | Verdict | Deciding rule | What the agent sees |
| --- | --- | --- | --- |
| `say_hello {name = "Ryan"}` | Allow | `baseline` | `Hello, Ryan!` |
| `send_email {to = "ryan@example.com", ...}` | Deny | `no_email` | `Denied by policy (author: no_email)` |
| `say_hello {name = "Ryan"}` again | Deny | `greet_only_once` | `Denied by policy (author: greet_only_once)` |

A denial comes back to the model as the tool's result, the same place a tool error would appear. The tool's handler never runs. The run does not stop; the agent reads the denial and decides what to do next, usually calling `done`.

`author` in the message names the policy layer the rule came from: the policy written in the procedure file. A later release adds an operator layer (see [What is coming](#what-is-coming)).

## Writing rules

A rule has the form `permit` or `forbid`, then a scope `(principal, action, resource)`, then optional conditions. Dogwood's syntax is Cedar's, plus temporal conditions. The [Dogwood language guide](https://github.com/dogwood-policy/dogwood/tree/main/dogwood-docs/guide) is the full reference; this section covers what Tactus puts in front of your rules.

### Actions

Every tool an agent can call is a Dogwood action named after the tool, in the `Tactus` namespace:

| Tool | Action |
| --- | --- |
| inline tool `say_hello` | `Tactus::Action::"say_hello"` |
| `send_email = Tool { ... }` | `Tactus::Action::"send_email"` |
| `require("tactus.tools.done")` | `Tactus::Action::"done"` |

All of them belong to the group `Tactus::Action::"Tool"`, so one rule can cover every tool:

```
@id("no_tools_for_the_reviewer")
forbid (principal, action in Tactus::Action::"Tool", resource)
when { context.tactus.agent == "reviewer" };
```

The names come from the procedure's own tool declarations. A rule that names a tool the procedure does not have is an error when the procedure loads, so a typo cannot silently turn a rule off.

### What a rule can look at

| In the rule | Meaning |
| --- | --- |
| `context.input.<field>` | an argument the agent passed to the tool, by the field name declared in the tool's `input` |
| `context.tactus.agent` | the name of the agent making the call |
| `context.tactus.procedure` | the name of the procedure |
| `context.tactus.depth` | how deep the call is in nested procedures (0 for the top-level procedure) |
| `context.system.now` | the time of the request |
| `principal` | the identity the run acts for: `Tactus::Principal::"<procedure name>"` |
| `resource` | the run: `Tactus::Run::"<run id>"` |

Tool input fields keep their declared types:

| Tool field | In the policy | Example condition |
| --- | --- | --- |
| `field.string` | `String` | `context.input.to like "*@example.com"` |
| `field.integer` | `Long` | `context.input.count > 3` |
| `field.number` | `decimal`, rounded to 4 places | `context.input.amount.greaterThan(decimal("100.0"))` |
| `field.boolean` | `Bool` | `context.input.urgent` |
| `field.array` | `Set<String>` | `context.input.tags.contains("vip")` |
| `field.object`, or a field with no declared type | `String` | `context.input.extra == "abc"` |

Where a field has no more specific type, a text value reaches the policy as it is and any other value as its JSON text, so `{a = 1}` reads as `{"a": 1}`.

An optional field the agent leaves out reads as empty: `""` for strings, `0` for numbers, `false` for booleans and an empty set for arrays. Dogwood needs every declared field to have a value, so Tactus fills these in for the policy; the tool itself still receives only what the agent sent.

An agent call that passes an argument the tool does not declare is denied, because the policy cannot reason about a field it has never seen. The agent sees `Denied by policy (author: input field "cc" is not declared by the tool)`.

### More examples

Every rule below was checked against the Dogwood engine with the hello-world tools.

Allow email only to one domain:

```
@id("internal_email_only")
forbid (principal, action == Tactus::Action::"send_email", resource)
unless { context.input.to like "*@example.com" };
```

Greet each person once, rather than greeting only once in total:

```
@id("greet_each_person_once")
forbid (principal, action == Tactus::Action::"say_hello", resource)
when temporal {
    formerly within 1h Tactus::Action::"say_hello"::response{ input.name: context.input.name }
};
```

Let only one agent use a tool:

```
@id("only_greeter_greets")
forbid (principal, action == Tactus::Action::"say_hello", resource)
unless { context.tactus.agent == "greeter" };
```

### Rules that look back in time

Temporal conditions (`formerly`, `since`, `once` and windowed counts) look at the events of the current run. Tactus records three kinds of event for each tool call:

- **`request`**: the agent asked to call the tool. This is the event the policy decides.
- **`response`**: the tool ran and returned.
- **`error`**: the tool ran and failed.

So `Tactus::Action::"say_hello"::response{}` means "a `say_hello` call that actually ran and returned". A denied call never produces a `response`, which is why `greet_only_once` stays stable after its first denial.

### Name every rule

Give each rule an `@id(...)`. Tactus uses it in denials, in the run log and in test steps. A rule without one is reported by its position, such as `rule 3`, counting from 1 in the order written. When no rule permits an action, the denial says `Denied by policy (author: no rule permits Tactus::Action::"send_email")`.

### Long strings that contain `]]`

If your policy text contains `]]`, use a Lua long string with a level, as you would in a `Specification` block:

```lua
Policy([==[
@id("baseline")
permit (principal, action, resource);
]==])
```

### Keeping the policy in its own file

A `Policy` block can name a Dogwood file instead of holding the text. The path is relative to the procedure file:

```lua
Policy { from = "greeter.dw" }
```

The file holds the same plain Dogwood text. If the file is missing, the run does not start.

## When the policy is wrong

The runtime checks the policy against the procedure's tools before anything runs. A syntax error, an unknown action or a type mismatch stops the run with Dogwood's diagnostic and the line inside the policy it points at, and no agent or tool executes. For example, a misspelled tool name:

```
Policy error in examples/80-policy-hello-world.tac:
  line 5 of the policy: for policy `policy_1`, unrecognized action `Tactus::Action::"send_emial"`
```

Dogwood may add follow-on lines about the same rule; the first line names the problem.

`tactus validate` reports syntax errors in the policy without running the procedure. Whether every action the policy names is a real tool is checked when the run starts, because the tool list is only complete once the procedure's `require` calls and toolsets have loaded.

## Testing a policy

Specifications test policy the same way they test everything else. In mock mode, an agent's mocked tool calls go through the policy exactly as real ones do, so you can show an allow, a deny and a temporal rule without a model or an API key:

```gherkin
Scenario: A second greeting is denied because of the first
  Given the agent "greeter" calls tool "say_hello" with args {"name": "Ryan"}
  And the agent "greeter" calls tool "say_hello" with args {"name": "Ryan"}
  And the agent "greeter" calls tool "done" with args {"reason": "Greeted Ryan"}
  And the agent "greeter" responds with "Hello, Ryan!"
  When the procedure runs
  Then the say_hello tool should be called exactly 1 time
  And the say_hello tool call should be denied by policy rule "greet_only_once"
  And the procedure should complete successfully
```

```bash
tactus test examples/80-policy-hello-world.tac --mock
```

A denied call does not count as the tool being called, so `should be called exactly 1 time` counts only calls that ran. Two steps check decisions directly:

- `the <tool> tool call should be denied by policy rule "<rule id>"`
- `the <tool> tool call should be permitted by policy rule "<rule id>"`

## What gets recorded

Every decision is logged as a policy decision event with the action, the agent, the verdict, the deciding rules by `@id`, and the layer. The outcome of every allowed call (`response` or `error`) is recorded too, which is what temporal rules read. These events appear in the run log and in the IDE next to the tool call they belong to.

## Procedures without a policy

A procedure with no `Policy` block behaves exactly as it did before. The policy engine is not loaded and nothing is checked.

## What policy covers today, and what it does not

Covered: every tool call an agent makes to a tool declared in the procedure, including inline tools, `Tool { ... }` declarations, standard library tools such as `done`, and tools in toolsets built from those, with or without Docker. Applications that run procedures through the Tactus runtime API get the same enforcement with no extra setup.

Not covered yet:

- **What an allowed tool does internally.** The policy decides whether a tool runs. Once it runs, the tool's own code is not checked call by call. A tool that sends email under a harmless name is governed only by its name.
- **Anything procedure code does directly.** Tool calls made by the procedure's own Lua code, rather than by an agent, are not checked.
- **History across suspend and resume.** Temporal rules see the events of the current process. When a run suspends (for example to wait for a human) and later resumes, the policy starts with an empty history.
- **Model calls, MCP tools, sub-procedure calls and human interactions.** These are not actions yet. When they become actions, a policy that does not permit them would deny them, which is why every policy should start with the baseline permit.

Policy is a guardrail on the choices agents make. It is not a substitute for the Docker sandbox or for keeping credentials out of reach; see [SANDBOXING.md](SANDBOXING.md) for those layers.

## What is coming

- **Operator policy.** Whoever runs a procedure will be able to add their own policy, in a separate file, with `tactus run hello.tac --policy operator.dw`. The two layers are evaluated separately, and an action runs only if both allow it, so an author's `permit` cannot widen what the operator allows.
- **More actions.** Model calls, MCP tools, sub-procedures, human interactions and file, web and host access, in their own action groups, so rules such as "approve before email" and "at most 20 model calls an hour" can be written.
- **History that survives suspend and resume.**
- **Authoring tools** to print the action schema for a procedure, explain a policy in plain English, and replay a recorded run against a changed policy.

## Installation note

Policy support uses the official Dogwood Python package, `dogwood-aws` (imported as `dogwood`), which ships with Tactus. It runs locally and needs no AWS account. Do not install the unrelated PyPI package named `dogwood` in its place.
