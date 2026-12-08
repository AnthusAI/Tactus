# Policy

> **Preview.** Policy is a preview until policy covers model calls, MCP tools, sub-procedures and human interactions in a later release. Write the baseline permit shown below and your policy will keep working when that coverage arrives.

A policy is a set of rules, written in [Dogwood](https://github.com/dogwood-policy/dogwood), that decides which actions an agent may take. The procedure's author writes one inside the procedure file, next to the agents it governs. Whoever runs the procedure can add their own in a separate file; see [Operator policy](#operator-policy). The Tactus runtime checks every tool call an agent makes against the policy before the tool runs.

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

`author` in the message names the policy layer the rule came from: the policy written in the procedure file. Whoever runs the procedure can add a second layer of their own; see [Operator policy](#operator-policy).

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

## Operator policy

The `Policy` block is written by the procedure's author. Whoever runs the procedure, the operator, can add a second policy of their own, kept in a separate Dogwood file. The procedure cannot see, change or switch off the operator's policy.

**An action runs only when both policies allow it.** The two are never combined into one rule set. Tactus asks each policy separately and denies the action if either one says no, so an author's `permit` cannot widen what the operator allows, and the operator's `permit` cannot widen what the author allows.

### Hello world for operators

This procedure refunds orders. Its author lets the agent refund each order once. The full file, with its specifications, is [`examples/81-policy-operator-refunds.tac`](../examples/81-policy-operator-refunds.tac).

```lua
local done = require("tactus.tools.done")

support = Agent {
    provider = "openai",
    model = "gpt-4o-mini",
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
```

The operator, who runs this procedure for real customers, caps every refund at 100. Their policy lives in their own file, [`examples/policies/refund-limits.dw`](../examples/policies/refund-limits.dw):

```
@id("baseline")
permit (principal, action, resource);

@id("refund_cap")
forbid (principal, action == Tactus::Action::"refund", resource)
when { context.input.amount.greaterThan(decimal("100.0")) };

@id("no_wire_transfers")
forbid (principal, action == Tactus::Action::"wire_transfer", resource);
```

They pass it with `--policy`:

```bash
tactus run examples/81-policy-operator-refunds.tac \
    --policy examples/policies/refund-limits.dw \
    --param order_id=A100 --param amount=5000
```

The operator file is plain Dogwood, written against the same actions and context as the `Policy` block (see [Writing rules](#writing-rules)). There is nothing Tactus-specific to learn for the operator layer.

### What both layers decide together

Suppose the agent asks for these refunds, in this order, in one run:

| Agent asks for | Author policy | Operator policy | Result | What the agent sees |
| --- | --- | --- | --- | --- |
| `refund {order_id = "A100", amount = 5000}` | Allow (`baseline`) | Deny (`refund_cap`) | Deny | `Denied by policy (operator: refund_cap)` |
| `refund {order_id = "A100", amount = 50}` | Allow (`baseline`) | Allow (`baseline`) | Allow | `Refunded 50 on order A100` |
| `refund {order_id = "A100", amount = 50}` again | Deny (`one_refund_per_order`) | Allow (`baseline`) | Deny | `Denied by policy (author: one_refund_per_order)` |
| `refund {order_id = "A100", amount = 5000}` again | Deny (`one_refund_per_order`) | Deny (`refund_cap`) | Deny | `Denied by policy (operator: refund_cap; author: one_refund_per_order)` |

In the first row, the author's `baseline` permits everything, but the refund of 5000 is still denied, because the operator's policy is asked on its own and says no. In the third row it is the other way round: the operator allows the refund and the author's rule stops it.

A denial names every layer that refused, operator first, each with its deciding rules. When only one layer refuses, only that layer is named.

### Both layers see the same history

Every request goes to both layers, even one that the first layer has already denied, and every outcome is recorded in both. So a temporal rule in one layer counts attempts that the other layer blocked. For example, with the author's `Policy` block forbidding `send_email`, this operator rule still stops refunds after the agent has *tried* to send an email:

```
@id("no_refunds_after_an_email_attempt")
forbid (principal, action == Tactus::Action::"refund", resource)
when temporal { formerly within 1h Tactus::Action::"send_email"::request{} };
```

### Where an operator policy comes from

There is one operator policy per run. Tactus looks for it in these places, and the first one found is used. They are not combined.

| Where | How | Used by |
| --- | --- | --- |
| Command line | `tactus run hello.tac --policy operator.dw` | `tactus run` |
| Python API | `TactusRuntime(..., operator_policy_file="operator.dw")` or `operator_policy_source="..."` | applications that embed Tactus |
| User configuration | `operator_policy: ~/policies/operator.dw` in `~/.tactus/config.yml` or `$XDG_CONFIG_HOME/tactus/config.yml` | `tactus run`, the IDE |
| System configuration | `operator_policy: /etc/tactus/operator.dw` in `/etc/tactus/config.yml` or `/usr/local/etc/tactus/config.yml` | `tactus run`, the IDE |

A relative path in a configuration file is relative to that configuration file. A relative path on the command line is relative to the current directory.

Applications that embed Tactus get exactly the operator policy they pass; the runtime does not read configuration files on its own. To apply the same policy `tactus run` would, call `operator_policy_file_from_configuration()` from `tactus.policy.operator_policy_sources` and pass the result as `operator_policy_file`.

```python
from tactus.core.runtime import TactusRuntime

runtime = TactusRuntime(
    procedure_id="refunds",
    operator_policy_file="/etc/myapp/refund-limits.dw",
)
result = await runtime.execute(source=procedure_source, context={"order_id": "A100", "amount": 5000})
```

#### Configuration that travels with a procedure is ignored

`operator_policy` is read only from user and system configuration. It is ignored, with a warning, in every configuration file that can ship alongside a procedure: the sidecar file (`hello.tac.yml`), a `.tactus/config.yml` in the procedure's directory or any directory above it, and the project configuration in the current directory. Those files are under the author's control, and a procedure must not be able to bring its own operator policy, or clear the operator's.

```
Ignoring operator_policy in examples/81-policy-operator-refunds.tac.yml: an operator policy is read only from the command line, the Python API, or user or system configuration.
```

### If the operator policy cannot be used, nothing runs

An operator policy that is named but cannot be read, does not parse, or does not type-check against the procedure's tools stops the run before any agent or tool executes. Tactus never falls back to running without it. For example, comparing the decimal `amount` with `>` instead of `.greaterThan(...)`:

```
Policy error in operator policy examples/policies/refund-limits.dw:
  line 6 of the policy: for policy `policy_1`, unexpected type: expected Long but saw decimal
```

Types come from the procedure's tool declarations, so a rule that type-checks against one procedure can fail against another that declares the same field differently. That procedure does not run under the policy until one of them changes.

The error names the operator file, so you can tell it apart from an error in the procedure's own `Policy` block.

### Rules about tools a procedure does not have

An operator policy is usually written once and applied to many procedures, so it will name tools that a given procedure does not have. In the operator layer that is not an error:

- A rule whose scope names only tools this procedure does not have is set aside for this run, because it could never match. `no_wire_transfers` above is set aside for the refund procedure, which has no `wire_transfer` tool.
- A temporal condition that mentions a missing tool reads as an event that never happened. So a rule such as "forbid `send_email` unless `manager_approval` responded in the last hour" forbids every email in a procedure that has no `manager_approval` tool, which is the safe reading.

Tactus logs a warning naming each missing tool and each rule it set aside:

```
[POLICY] Operator policy names tools this procedure does not have: wire_transfer. Set aside for this run: no_wire_transfers.
```

The author's `Policy` block stays strict: the author knows the procedure's tools, so a name that is not one of them is still an error there.

The price of this leniency is that a misspelled tool name in an operator `forbid` rule turns that rule off, with only the warning above to show it. Read the warnings when you first apply a policy, and prefer an allow-list when it matters, because a misspelled `permit` fails closed.

### Two ways to write an operator policy

**A deny-list** starts from the baseline permit and forbids what the operator never wants, as in the refund example. It suits a policy shared by many procedures, because tools it does not mention keep working.

**An allow-list** permits only what the operator has approved. Everything else is denied, including tools the operator has not thought about, so it is the safer choice for a procedure you are about to run unattended. It must permit `done` and any other tool the procedure needs to finish:

```
@id("allow_done")
permit (principal, action == Tactus::Action::"done", resource);

@id("small_refunds_only")
permit (principal, action == Tactus::Action::"refund", resource)
when { context.input.amount.lessThanOrEqual(decimal("100.0")) };
```

With this allow-list, the refund of 5000 is denied as `Denied by policy (operator: no rule permits Tactus::Action::"refund")`, even though the author's `baseline` permits it. This is the case a merged rule set gets wrong: pasted into one policy, the author's `baseline` would permit the refund of 5000.

### A procedure with no Policy block

An operator policy applies on its own when the procedure has no `Policy` block. The operator layer is then the only one asked.

### Testing a procedure under an operator policy

`tactus test` does not read operator policy from configuration, so a procedure's specifications mean the same thing on every machine. To check whether a procedure's specifications still pass under your policy, pass it explicitly. It applies to every scenario that does not name its own operator policy:

```bash
tactus test refunds.tac --mock --policy operator.dw
```

A scenario can also name an operator policy file, relative to the procedure file. This is how the example's specifications show both layers at work:

```gherkin
Scenario: The operator's cap denies a refund the author permits
  Given the operator policy "policies/refund-limits.dw"
  And the agent "support" calls tool "refund" with args {"order_id": "A100", "amount": 5000}
  And the agent "support" calls tool "done" with args {"reason": "Refund was refused"}
  And the agent "support" responds with "I could not refund that amount."
  When the procedure runs
  Then the refund tool should not be called
  And the refund tool call should be denied by operator policy rule "refund_cap"
  And the procedure should complete successfully
```

The policy steps name a layer when it matters:

- `the <tool> tool call should be denied by operator policy rule "<rule id>"`
- `the <tool> tool call should be denied by author policy rule "<rule id>"`
- `the <tool> tool call should be permitted by operator policy rule "<rule id>"`
- `the <tool> tool call should be permitted by author policy rule "<rule id>"`

The steps without a layer, such as `should be denied by policy rule "<rule id>"`, match a rule in either layer.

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

Every decision is logged as a policy decision event with the action, the agent and the combined verdict, plus one entry per layer with that layer's own verdict and deciding rules by `@id`. A layer that is not present has no entry. The outcome of every allowed call (`response` or `error`) is recorded too, which is what temporal rules read. These events appear in the run log and in the IDE next to the tool call they belong to.

## Procedures without a policy

A procedure with no `Policy` block, run with no operator policy, behaves exactly as it did before. The policy engine is not loaded and nothing is checked.

## What policy covers today, and what it does not

Covered: every tool call an agent makes to a tool declared in the procedure, including inline tools, `Tool { ... }` declarations, standard library tools such as `done`, and tools in toolsets built from those, with or without Docker. Applications that run procedures through the Tactus runtime API get the same enforcement with no extra setup.

Not covered yet:

- **What an allowed tool does internally.** The policy decides whether a tool runs. Once it runs, the tool's own code is not checked call by call. A tool that sends email under a harmless name is governed only by its name.
- **Anything procedure code does directly.** Tool calls made by the procedure's own Lua code, rather than by an agent, are not checked.
- **History across suspend and resume.** Temporal rules see the events of the current process. When a run suspends (for example to wait for a human) and later resumes, the policy starts with an empty history.
- **Model calls, MCP tools, sub-procedure calls and human interactions.** These are not actions yet. When they become actions, a policy that does not permit them would deny them, which is why every policy should start with the baseline permit.

An operator policy governs exactly the same actions as the `Policy` block, checked at the same point in the runtime.

Policy is a guardrail on the choices agents make. It is not a substitute for the Docker sandbox or for keeping credentials out of reach; see [SANDBOXING.md](SANDBOXING.md) for those layers.

## What is coming

- **More actions.** Model calls, MCP tools, sub-procedures, human interactions and file, web and host access, in their own action groups, so rules such as "approve before email" and "at most 20 model calls an hour" can be written.
- **History that survives suspend and resume.**
- **Authoring tools** to print the action schema for a procedure, explain a policy in plain English, and replay a recorded run against a changed policy.

## Installation note

Policy support uses the official Dogwood Python package, `dogwood-aws` (imported as `dogwood`), which ships with Tactus. It runs locally and needs no AWS account. Do not install the unrelated PyPI package named `dogwood` in its place.
