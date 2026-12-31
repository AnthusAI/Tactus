# Policy

A policy is a set of rules, written in [Dogwood](https://github.com/dogwood-policy/dogwood), that decides which actions an agent may take. The procedure's author writes one inside the procedure file, next to the agents it governs. Whoever runs the procedure can add their own in a separate file; see [Operator policy](#operator-policy). The Tactus runtime checks every action against the policy before it happens: every tool call, MCP tool call and model call an agent makes, every sub-procedure call, and every interaction with a person.

**Policy governs what agents do.** When an agent asks to call a tool, the runtime asks the policy first. If the policy allows it, the tool runs. If the policy denies it, the tool does not run, the agent is told which rule denied it, and the run carries on so the agent can choose something else.

Because every action is recorded, rules can depend on what already happened in the run: allow email only after a person approved it, cap how many emails go out in ten minutes, or forbid sending anything once a sensitive file was read.

This works the same way whether the procedure runs in the Docker sandbox or directly on the host, because the check happens inside the Tactus runtime, not in the container.

## Hello world

This procedure has a greeter agent with two tools. Its policy lets it greet once and never send email. The full file, with its specifications, is [`examples/80-policy-hello-world.tac`](../examples/80-policy-hello-world.tac).

```lua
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

Every action has a Dogwood name in the `Tactus` namespace and belongs to a group, so one rule can cover a whole kind of action:

| What happens | Action | Group | `context.input` |
| --- | --- | --- | --- |
| an agent calls a tool declared in the procedure | `Tactus::Action::"<tool name>"`, such as `"send_email"` | `"Tool"` | the tool's arguments |
| an agent calls an MCP tool | `Tactus::Action::"<server>_<tool>"`, such as `"filesystem_read_file"` | `"McpTool"`, and `"mcp.<server>"` | the tool's arguments |
| an agent calls its model | `Tactus::Action::"model.call"` | `"Model"` | `provider`, `model` |
| procedure code calls a sub-procedure | `Tactus::Action::"procedure.call"` | `"Procedure"` | `name` |
| procedure code asks a person | `Tactus::Action::"human.approve"`, `"human.input"`, `"human.review"`, `"human.select"`, `"human.inputs"`, `"human.multiple"`, `"human.notify"`, `"human.escalate"`, `"human.upload"`, `"human.custom"` | `"Human"` | `message` |
| procedure code calls a tool directly | the tool's own action, such as `Tactus::Action::"send_email"` | the tool's groups | the tool's arguments |
| procedure code uses a `Model` | `Tactus::Action::"model.predict"` | `"Model"` | `name`, `type` |
| procedure code asks a `Decision` | `Tactus::Action::"<decision name>"` | `"Decision"` and `"Model"` | `provider`, `model`, `question_count` |
| procedure code reads a file | `Tactus::Action::"file.read"` | `"File"` | `path` |
| procedure code writes a file | `Tactus::Action::"file.write"` | `"File"` | `path` |
| procedure code searches or researches the web | `Tactus::Action::"web.search"`, `"web.synthesize"`, `"web.research"` | `"Web"` | `provider`, `query` |
| procedure code calls a host function | `Tactus::Action::"host.call"` | `"Host"` | `name` |
| procedure code reads an environment variable with `os.getenv` | `Tactus::Action::"env.read"` | `"Environment"` | `name` |
| a reactive procedure accepts an event | `Tactus::Action::"event.receive"` | `"Event"` | `source`, `kind`, `id` |
| a reactive procedure's timer or silence rule is about to fire | `Tactus::Action::"timer.fire"` | `"Timer"` | `name`, `kind` (`"timer"` or `"silence"`) |
| a reactive procedure's outbox is about to dispatch a message | `Tactus::Action::"outbox.send"` | `"Outbox"` | `channel`, `id`, `to`, `subject`, `body_length` |

A tool declared with `use = "cli.<program>"` runs a program, and one declared with `use = "plugin.<module>.<function>"` imports and runs a Python function. Each is a tool action like any other, and also belongs to the group `"Command"` or `"PythonFunction"`.

Tool actions are named exactly as the agent sees the tool:

| Tool | Action |
| --- | --- |
| inline tool `say_hello` | `Tactus::Action::"say_hello"` |
| `send_email = Tool { ... }` | `Tactus::Action::"send_email"` |
| `require("tactus.tools.done")` | `Tactus::Action::"done"` |

A rule over a group covers every action in it:

```
@id("no_tools_for_the_reviewer")
forbid (principal, action in Tactus::Action::"Tool", resource)
when { context.tactus.agent == "reviewer" };
```

The names come from the procedure's own tool declarations and the tools its MCP servers list. A rule that names a tool the procedure does not have is an error when the run starts, so a typo cannot silently turn a rule off.

### What a rule can look at

| In the rule | Meaning |
| --- | --- |
| `context.input.<field>` | the action's input: a tool argument by its declared name, or the fields in the table above |
| `context.tactus.agent` | the name of the agent making the call (empty for sub-procedure calls and human interactions made by procedure code) |
| `context.tactus.procedure` | the name of the procedure taking the action |
| `context.tactus.depth` | how deep the call is in nested procedures (0 for the top-level procedure) |
| `context.system.now` | the time of the request |
| `principal` | the identity the run acts for: `Tactus::Principal::"<procedure name>"` |
| `resource` | the run: `Tactus::Run::"<run id>"` |

Tool input fields keep their declared types:

| Tool field | In the policy | Example condition |
| --- | --- | --- |
| `field.string` | `String` | `context.input.to like "*@example.com"` |
| `field.integer` | `Long` | `context.input.count > 3` |
| `field.number` | `decimal` with 4 places (a value with more places is refused, not rounded) | `context.input.amount.greaterThan(decimal("100.0"))` |
| `field.boolean` | `Bool` | `context.input.urgent` |
| `field.array` | `Set<String>` | `context.input.tags.contains("vip")` |
| `field.object`, or a field with no declared type | `String` | `context.input.extra == "abc"` |

Where a field has no more specific type, a text value reaches the policy as it is and any other value as its JSON text, so `{a = 1}` reads as `{"a": 1}`.

**An omitted number reads as 0.** A tool call that leaves out an optional `field.number` is checked as `0`, so a rule such as `context.input.amount.greaterThan(decimal("100.0"))` does not match it. If a tool can act on a whole order when the amount is omitted, either make the field `required = true` or write a rule that also covers the omitted case.

**Rules see a call's input, not what an earlier tool returned.** Tool results are not declared to the policy, so a rule cannot say "deny the refund when the order lookup said the order is final sale". Two workarounds: make the fact a field of the call (the procedure or the agent's instructions pass `final_sale` into `refund`, and the rule tests `context.input.final_sale`), or check the fact in the tool's own code and return an error.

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

## One example for each kind of action

Every rule in this section was checked against the Dogwood engine.

### Tools

```
@id("internal_email_only")
forbid (principal, action == Tactus::Action::"send_email", resource)
unless { context.input.to like "*@example.com" };
```

### MCP tools

A procedure that uses an MCP server, such as `Toolset "files" { use = "mcp.filesystem" }`, gets one action for each tool the server lists, named as the agent sees it. This rule lets agents read files but never write them:

```
@id("read_only_files")
forbid (principal, action == Tactus::Action::"filesystem_write_file", resource);
```

A rule over the server's group covers every tool it lists, including tools added to the server later:

```
@id("no_filesystem_for_the_reviewer")
forbid (principal, action in Tactus::Action::"mcp.filesystem", resource)
when { context.tactus.agent == "reviewer" };
```

Policy decides which calls reach the server. It does not see what the server process does once called.

### Model calls

Each time an agent is about to call its model, the policy decides first, before the provider is contacted. A tool loop that calls the model three times in one turn is three `model.call` actions.

```
@id("approved_models_only")
@description("Only gpt-6-luna is approved for this procedure")
forbid (principal, action == Tactus::Action::"model.call", resource)
unless { context.input.model like "gpt-6-luna*" };
```

When a model call completes, its `response` carries the token counts as `output.input_tokens` and `output.output_tokens`, so rules can look back at usage.

### Decisions

Each `Decision` block is an action named after it. Unlike other actions, its answers are recorded, so a rule can require that a decision passed before something else runs.

```
@id("send_only_after_a_passed_check")
forbid (principal, action == Tactus::Action::"send_reply", resource)
unless temporal {
    formerly within 5m Tactus::Action::"reply_check"::response{ output.safe_to_send.verdict: "yes" }
};
```

For each declared question the response records `verdict`, plus `probability` for a yes or no question, `choice` and `confidence` for a choice, and `score`, `level` and `confidence` for a score. The evidence is never recorded. A rule on `Tactus::Action::"Decision"` covers every decision, and a rule on `Tactus::Action::"Model"` covers decisions as well as agent model calls. See [DECISIONS.md](DECISIONS.md#policy) and `examples/75-decision-guards-an-action.tac`.

### Sub-procedures

```
@id("no_deep_delegation")
forbid (principal, action == Tactus::Action::"procedure.call", resource)
when { context.tactus.depth >= 2 };
```

A sub-procedure is part of the same run. Its actions are decided by the calling procedure's policy and by the sub-procedure's own `Policy` block if it has one, and both must allow. They share one history, so a rule that counts emails counts the ones sent by sub-procedures too, and a sub-procedure's rule that needs an approval sees an approval the caller already got.

The calling procedure's policy is checked against the caller's own tools when the run starts, before any sub-procedure is loaded, so it cannot name a tool that only a sub-procedure has. To govern a sub-procedure's tools from the caller, use a group and the procedure's name:

```
@id("mailer_sends_no_mail")
forbid (principal, action in Tactus::Action::"Tool", resource)
when { context.tactus.procedure == "mailer" && context.tactus.agent == "sender" };
```

`context.tactus.procedure` is the name of the procedure file the action happens in, without `.tac`. A denial names the sub-procedure's own policy as `author (mailer)`, so you can tell which file's rule refused:

```
Denied by policy (author (mailer): approve_before_email)
```

An operator policy applies to sub-procedures too, with the same single history.

### Human interactions

```
@id("approve_before_email")
@description("Email needs a person's approval in the last hour")
forbid (principal, action == Tactus::Action::"send_email", resource)
unless temporal {
    formerly within 1h Tactus::Action::"human.approve"::response{ output.approved: true }
};
```

When `Human.approve` returns, Tactus records a `response` whose `output.approved` is `true` or `false`. A rejection is recorded too, so it does not unlock anything. `Human.review` records its decision as `output.decision`. What a person types into `Human.input` is not recorded, because it may be private.

### Procedure code

Procedure code, the Lua in the `Procedure` block and in the functions it calls, is governed as well as agents. When it reads or writes a file, searches the web, uses a `Model`, calls a host function or calls a tool directly, the policy decides first. A denial raises a `PolicyDenied` error, as it does for sub-procedures and people, so the code can catch it with `pcall`.

```
@id("reports_folder_only")
@description("This procedure may only write into reports/")
forbid (principal, action == Tactus::Action::"file.write", resource)
unless { context.input.path like "reports/*" };

@id("no_web_for_the_draft_step")
forbid (principal, action in Tactus::Action::"Web", resource)
when { context.tactus.procedure == "draft" };
```

`context.tactus.agent` is empty for actions taken by procedure code, so a rule can tell them apart from an agent's:

```
@id("agents_never_write_files")
forbid (principal, action == Tactus::Action::"file.write", resource)
when { context.tactus.agent != "" };
```

A rule never sees the path as the procedure spelled it. Tactus resolves the path first, following `..` and symbolic links, and then:

- a file inside the base folder reaches the policy as its path relative to that folder, with forward slashes, such as `reports/summary.txt`;
- any other file reaches the policy as its resolved absolute path.

So `reports/../notes.txt`, `./notes.txt` and an absolute path to the same file are all `notes.txt` to a rule, and a link inside `reports/` that points outside the project is named by where it leads. A rule such as `unless { context.input.path like "reports/*" }` therefore holds however the path was written.

The base folder is the procedure's folder, for `File` and `tactus.io` alike. A file outside it is reachable only through `File`, and only in a folder the operator allowed (see [FILE_IO.md](FILE_IO.md#reading-files-somewhere-else)). On macOS, resolved absolute paths under `/tmp` and `/var` begin with `/private`.

Reads cover `File.read`, `File.exists`, `File.size`, every `tactus.io` reader, the directory listings (`fs.list_dir`, `fs.glob`) and the calls that list what a data file contains (`excel.sheets`, `hdf5.list`). Writes cover `File.write` and the `tactus.io` writers.

The full example is [`examples/84-policy-procedure-code.tac`](../examples/84-policy-procedure-code.tac).

#### Programs and Python functions need the operator's permit

A `cli.` or `plugin.` tool runs code that the policy cannot see into, so when a procedure has a policy, such a tool runs only if the **operator's** policy permits it. A `permit` in the author's `Policy` block is not enough, because the author is the one who declared the tool. With no operator policy, these tools are denied:

```
Denied by policy (operator: no operator policy permits Tactus::Action::"convert_pdf", which runs a program)
```

The operator allows one by naming it, or allows a whole group:

```
@id("allow_pdf_conversion")
permit (principal, action == Tactus::Action::"convert_pdf", resource);
```

A procedure with no policy at all still runs these tools for now, with one warning per run that lists them. A later release will deny them without an operator permit; `tactus run --require-command-permit`, `procedure_access.require_command_permit: true` in the user configuration, or `TACTUS_REQUIRE_COMMAND_PERMIT=1` turns that on today. See [UPGRADING.md](UPGRADING.md).

An operator policy that begins with the baseline `permit (principal, action, resource);` permits every action, and that includes every `cli.` and `plugin.` tool the procedure declares, which means any program the procedure names. If you run procedures you did not write, do not start the operator policy with the baseline permit: use an allow-list (see [Two ways to write an operator policy](#two-ways-to-write-an-operator-policy)), or add a rule that forbids the `"Command"` and `"PythonFunction"` groups and then permit the tools you have read.

A `cli.` tool passes whatever arguments it is given to the program, so it declares no input fields, and a rule cannot look at its `context.input`. Any tool that accepts arbitrary arguments is treated the same way: the policy sees only the fields the tool declares, instead of denying the call for the fields it does not.

#### Host functions

An application that embeds Tactus can register Python modules for procedures to `require` (see [SANDBOXING.md](SANDBOXING.md#host-registered-python-modules)). Under a policy, every call into such a module is a `host.call` action named by its dotted path, such as `primus.score.info`, as is every `Host.call("host.ping")` through the broker:

```
@id("read_only_primus")
forbid (principal, action == Tactus::Action::"host.call", resource)
unless { context.input.name like "primus.*.info" };
```

#### What procedure-code policy promises

Policy governs what the procedure does, provided the procedure is not actively attacking the runtime. That holds against mistakes and against procedures written by a model. It is not containment of hostile code: code that is built to escape needs the container sandbox, where policy is decided outside the container (see [Policy in the Docker sandbox](#policy-in-the-docker-sandbox)).

## Rules over the run's history

Temporal conditions (`formerly`, `since`, `once`, `count` and `sum`) look at the events of the current run. Tactus records three kinds of event for each action:

- **`request`**: something asked to take the action. This is the event the policy decides.
- **`response`**: the action happened and returned.
- **`error`**: the action happened and failed.

So `Tactus::Action::"say_hello"::response{}` means "a `say_hello` call that actually ran and returned". A denied call never produces a `response`, which is why `greet_only_once` stays stable after its first denial. Denied requests are still part of the history, so a rule that counts `request` events counts refused attempts too.

All events in a run share one principal, so an approval recorded by procedure code is visible to a rule about an agent's tool call.

The full example with the four rules below is [`examples/82-policy-approvals-and-limits.tac`](../examples/82-policy-approvals-and-limits.tac).

**Order:** forbid email once the secrets file has been read.

```
@id("no_email_after_secrets")
forbid (principal, action == Tactus::Action::"send_email", resource)
when temporal {
    formerly within 24h Tactus::Action::"read_notes"::response{ input.path: "secrets.txt" }
};
```

**Rate:** at most three emails sent in ten minutes. Counting `response` events means refused and failed attempts do not use up the allowance. The count is of emails already sent, so `3 <=` refuses the fourth. Read [Which event to count](#which-event-to-count) before you use this form for a hard limit.

```
@id("three_emails_per_ten_minutes")
forbid (principal, action == Tactus::Action::"send_email", resource)
when temporal {
    3 <= count for (t: Timepoint). where (
        formerly within 10m (Tactus::Action::"send_email"::response{ input.to: _ } && tp(t))
    )
};
```

**Total:** stop paying once 100 has been paid in the last hour.

```
@id("spend_cap")
forbid (principal, action == Tactus::Action::"pay", resource)
when temporal {
    100 <= sum a for (a: Long), (t: Timepoint). where (
        formerly within 1h (Tactus::Action::"pay"::response{ input.amount: a } && tp(t))
    )
};
```

The Dogwood package Tactus uses does not yet support arithmetic inside these comparisons, so a rule cannot add the amount being requested to the total already paid.

**Approval:** see `approve_before_email` above.

### Which event to count

A `response` means the tool returned. An `error` means the tool raised, and that says nothing about whether it did its work first: a tool can send the email and then fail while writing its log. So a limit that counts `response` events is a limit on calls that *reported success*, and a tool that fails after acting, or code written to do so, is not held by it.

For a hard limit on something with an effect in the world, count `request` events. Every attempt counts, whatever came of it:

```
@id("three_email_attempts_per_ten_minutes")
forbid (principal, action == Tactus::Action::"send_email", resource)
when temporal {
    4 <= count for (t: Timepoint). where (
        formerly within 10m (Tactus::Action::"send_email"::request{ input.to: _ } && tp(t))
    )
};
```

Two things differ from the `response` form. The request being decided is already part of the history, so a limit of three is written `4 <=`. And refused attempts count too, so once the limit is reached, further attempts keep the window full.

| You want | Count | A limit of N is written |
| --- | --- | --- |
| A hard cap on an action with an effect (send, pay, delete) | `request` | `N+1 <=` |
| A quota that failed or refused attempts should not use up, on a tool you trust to fail cleanly | `response` | `N <=` |

Dogwood has no "or" between events, so one rule cannot count responses and errors together. The same applies to `sum`: a total over `response` events leaves out calls that raised.

Windows are measured in whole seconds of wall-clock time, and the longest window a rule may use is 24 hours.

## Pausing and resuming

A procedure can pause in the middle of a run: to wait for a person, for child procedures, or until a scheduled time. It resumes later, often in a different process or on a different machine. The policy's history pauses and resumes with it. A rate limit counts the emails sent before the pause, and an approval given before the pause still counts after it.

The full example is [`examples/83-policy-history-across-a-pause.tac`](../examples/83-policy-history-across-a-pause.tac). Its secretary sends two emails, then the procedure asks a person whether to send more and pauses until they answer:

<!-- listing: skip because it excerpts the full example, whose agent is declared above the excerpt -->
```lua
Procedure {
    function(input)
        secretary({message = "Email a@example.com and b@example.com to say the report is ready."})
        local approved = Human.approve("Send the remaining emails?")
        if approved then
            secretary({message = "Now email c@example.com and d@example.com to say the report is ready."})
        end
        return { approved = approved }
    end
}
```

```
@id("three_emails_per_day")
forbid (principal, action == Tactus::Action::"send_email", resource)
when temporal {
    3 <= count for (t: Timepoint). where (
        formerly within 24h (Tactus::Action::"send_email"::response{ input.to: _ } && tp(t))
    )
};
```

After the person approves, possibly hours later and in another process, the secretary tries two more emails. The first is allowed because it is the third. The second is denied by `three_emails_per_day`, because the two sent before the pause are still in the history.

Windows count wall-clock time, including the time the run was paused. An approval written `within 1h` expires an hour after the person gave it, whether or not the run was paused in between.

### How the history is kept

Tactus writes every policy event to the run's storage as it happens: the `request` before the action starts, and its `response` or `error` afterwards. When the run resumes, Tactus reads the events back and rebuilds the policy's history before anything runs.

Resuming replays the procedure from the start, and steps that already finished return their saved results without running again. Those replayed steps add nothing to the history, because their events are already there. Anything that really runs again is decided again and recorded again. For example, an agent turn that was cut off before it finished runs again, and its tool calls are checked again.

If the process stops between a `request` and its outcome, the history keeps the request with no `response`. A rule over `response` events therefore does not count it as having happened.

The history lives with the run's other saved state. A new run of the procedure starts with an empty history, just as it starts with no saved steps.

### When the policy changes while a run is paused

Tactus stores a fingerprint of every policy layer when a run starts. If the author's `Policy` block or the operator's policy file is different when the run resumes, the run refuses to resume:

```
Policy error in examples/83-policy-history-across-a-pause.tac:
  The author policy changed while this run was paused. The run started under a
  different policy and does not resume under a new one. Use
  --accept-changed-policy to resume under the new policy.
```

On durable Lambda, this check does not cover a redeploy. A paused execution is pinned to the function version it started on, and that version contains the old policy, so it resumes under the old policy with no error. After tightening a policy there, run `tactus durable runs` and stop the runs on older versions with `tactus durable stop-runs --older-than-alias` (see [Policy across pauses](DURABLE_LAMBDA.md#policy-across-pauses)). On AgentCore, `tactus agentcore stop-session` does the same for a warm session after `update`.

A session that ran without any policy and then gains one starts its policy history at that run: what its earlier runs did is not in the history, so a rule such as `one_refund_per_order_per_day` does not see a refund made before the policy existed. The first run under the new policy logs a warning saying so.

A short-run session is different between runs: once a run has finished, the next event starts a new run, so it runs under the policy deployed now without the flag, and the session's saved history still counts toward rules such as `one_refund_per_order_per_day`. Only a short run that paused (waiting for a person or a time) and resumes is refused. The first run under the new policy logs one warning per changed layer ("changed since this session's last run") and one for each saved decision the new policy would have made differently; later runs do not repeat them.

To resume anyway, pass `--accept-changed-policy` to `tactus run`, or `accept_changed_policy=True` to `TactusRuntime`. Tactus then applies the new rules to the recorded history and logs a warning for every recorded decision the new policy would have made differently, for example:

```
Policy warning: author: send_email was recorded as allow but the policy now says deny
```

Decisions already made are not undone. The new rules apply from the point of resuming.

A paused run also refuses to resume when the saved files were changed outside Tactus. The policy history file is signed as a hash chain, with the head kept beside it, so deleting, editing or reordering lines (for example to reset a rate limit's count) is refused with an error that names the file and `--accept-unverified-state`. The signing key lives outside the project (`~/.tactus/integrity.key`, or the file named by `TACTUS_INTEGRITY_KEY_FILE`). History written by an older version loads with a warning and is signed from the next event on. See [Upgrading](UPGRADING.md#a-resumed-run-is-checked-against-its-source-inputs-and-saved-files).

### Storage backends

Both built-in storage backends keep the policy history: in-memory storage (`tactus run --storage memory`) keeps it for as long as the process runs, and file storage, the default for `tactus run`, keeps it on disk next to the run's saved steps, so a run can resume in another process. Each `tactus run` has its own run id and its own history; see [Resuming a run](RESUMING_RUNS.md). An application that embeds Tactus with its own storage backend needs two more methods to run procedures that have a policy:

```python
def append_policy_event(self, procedure_id: str, policy_event: dict) -> None: ...
def load_policy_events(self, procedure_id: str) -> list[dict]: ...
```

`append_policy_event` must keep events in the order they arrive and must have saved the event before it returns. `load_policy_events` returns them in that order. An event is a plain JSON-compatible dictionary, so a backend can store it as it is. The policy fingerprints are stored the same way, as events of their own.

With a backend that lacks these methods, a procedure that has a policy does not start, and the error names the backend:

```
Policy error: the storage backend MyAppStorage cannot keep a policy history,
so a procedure with a policy cannot run on it. Add append_policy_event and
load_policy_events to the backend.
```

Procedures without a policy run on any backend exactly as before.

## Denials

### Name every rule

Give each rule an `@id(...)`. Tactus uses it in denials, in the run log and in test steps. A rule without one is reported by its position, such as `rule 3`, counting from 1 in the order written. When no rule permits an action, the denial says `Denied by policy (author: no rule permits Tactus::Action::"send_email")`.

Add a `@description(...)` to tell the agent why. It is appended to the denial, so the model can explain the refusal or choose another way:

```
Denied by policy (author: approve_before_email: Email needs a person's approval in the last hour)
```

### What a denial does

| Action | When denied |
| --- | --- |
| tool or MCP tool call | the tool does not run; the agent reads the denial as the tool's result and carries on |
| model call | the provider is not contacted; the agent's turn stops with a `PolicyDenied` error |
| sub-procedure call | the sub-procedure does not start; the call raises a `PolicyDenied` error |
| human interaction | the person is not asked; the call raises a `PolicyDenied` error |

A `PolicyDenied` error carries the same message as a tool denial. Procedure code can catch it with `pcall` like any other error; otherwise the procedure fails with that message.

## Existing Cedar policies

Dogwood is Cedar plus temporal conditions, so a policy file that holds only standard Cedar `permit` and `forbid` rules works unchanged. Cedar and temporal rules can sit in the same file.

## Where the policy text lives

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

The `Policy` block is written by the procedure's author. Whoever runs the procedure, the operator, can add a second policy of their own, kept in a separate Dogwood file. An agent cannot see, change or switch off the operator's policy, and neither can procedure code that runs in the Docker sandbox, where the policy is decided on the host. Without the container, `File` and `tactus.io` refuse the operator's policy file and the saved policy history, but the policy still runs in the same process as the procedure; see [What policy covers today, and what it does not](#what-policy-covers-today-and-what-it-does-not).

**An action runs only when both policies allow it.** The two are never combined into one rule set. Tactus asks each policy separately and denies the action if either one says no, so an author's `permit` cannot widen what the operator allows, and the operator's `permit` cannot widen what the author allows.

### Hello world for operators

This procedure refunds orders. Its author lets the agent refund each order once. The full file, with its specifications, is [`examples/81-policy-operator-refunds.tac`](../examples/81-policy-operator-refunds.tac).

```lua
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
```

The operator, who runs this procedure for real customers, caps every refund at 100. Their policy lives in their own file, [`examples/policies/refund-limits.dw`](../examples/policies/refund-limits.dw):

```
@id("baseline")
permit (principal, action, resource);

@id("refund_cap")
forbid (principal, action == Tactus::Action::"refund", resource)
unless {
    context.input has amount &&
    context.input.amount.greaterThan(decimal("0.0")) &&
    context.input.amount.lessThanOrEqual(decimal("100.0"))
};

@id("no_wire_transfers")
forbid (principal, action == Tactus::Action::"wire_transfer", resource);
```

The cap is written as what a refund must be (`forbid ... unless`), not as what it must not be. A rule that only said "forbid when the amount is greater than 100" would let through a refund with no amount at all, because a comparison against a missing value is simply not true, and it would let through a negative amount. Write a limit so that a call passes only when the argument is present and inside the range you mean. Amounts reach the policy as decimals with four places. A call whose number has more than four decimal places is refused rather than rounded, so a cap cannot be passed by a fraction the policy would not see.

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

The ready-made AWS entry points (the durable, reactive and short-run Lambda handlers, and the AgentCore runtime) read one environment variable instead: `TACTUS_OPERATOR_POLICY_PATH`, a policy file packaged with the code. `tactus agentcore package --operator-policy FILE` checks the file against each procedure, packages it and sets the variable; on Lambda, copy the file into the image and set the variable yourself (see [Durable Lambda](DURABLE_LAMBDA.md#your-own-handler)). A variable that names a missing file stops the host instead of running without the policy.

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

The `tool call` steps look at tools an agent called. For a tool that procedure code calls directly, or for a decision, use the `action` form: `the <action> action should be denied by policy rule "<rule id>"`.

## When the policy is wrong

The runtime checks the policy against the procedure's tools before anything runs. A syntax error, an unknown action or a type mismatch stops the run with Dogwood's diagnostic and the line inside the policy it points at, and no agent or tool executes. For example, a misspelled tool name:

```
Policy error in examples/80-policy-hello-world.tac:
  line 5 of the policy: for policy `policy_1`, unrecognized action `Tactus::Action::"send_emial"`
```

Dogwood may add follow-on lines about the same rule; the first line names the problem.

`tactus validate` reports syntax errors in the policy without running the procedure. Whether every action the policy names is a real tool is checked when the run starts, because the tool list is only complete once the procedure's `require` calls, toolsets and MCP servers have loaded.

When the run starts, Tactus also warns about any declared tool, MCP tool or agent model call that no `permit` could match, because a policy denies whatever it does not permit:

```
Policy warning: no permit matches Tactus::Action::"model.call" (agents: greeter)
```

A baseline `permit (principal, action, resource);` clears these warnings.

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

A denied call does not count as the tool being called, so `should be called exactly 1 time` counts only calls that ran. These steps check decisions directly:

- `the <tool> tool call should be denied by policy rule "<rule id>"`
- `the <tool> tool call should be permitted by policy rule "<rule id>"`
- `the <action> action should be denied by policy rule "<rule id>"` (or `permitted`), for any action, such as `model.call`, `human.approve` or `procedure.call`

A mocked agent turn counts as one model call, so rules about models are tested without a provider. Mocked people approve by default; these steps change their answer for a scenario:

- `the human rejects approval requests`
- `the human approves approval requests`

To test a rule across a pause, make the person answer only after the procedure resumes:

```gherkin
Scenario: The limit counts emails sent before the pause
  Given the human answers approval requests only after the procedure resumes
  And the agent "secretary" calls tool "send_email" with args {"to": "a@example.com", "body": "1"}
  When the procedure runs
  Then the procedure should be waiting for a person
  When the procedure resumes
  Then the procedure should complete successfully
```

`the procedure resumes` starts a fresh runtime on the same saved state, the way a second process would. Because replayed agent turns return their saved results, give each turn's mock the message it answers, so the resumed run picks the right one: `the agent "secretary" responds to "Now email c@example.com and d@example.com to say the report is ready." with "Sent the rest."`. Tool call steps that follow belong to that turn.

## Checking, explaining and replaying a policy

The `tactus policy` commands work on a procedure file without running its agents and without a model or API key. Each one loads the procedure the way a run would, so the tool list includes `require` calls, toolsets and MCP servers, and stops before any agent turn. Every command takes `--policy <file>` to include an operator policy.

### Check a policy

```bash
tactus policy validate examples/82-policy-approvals-and-limits.tac
```

```
author policy (examples/82-policy-approvals-and-limits.tac): OK, 5 rules
```

This catches everything a run would catch at start: syntax errors, actions the procedure does not have, type mismatches, and the warnings about actions no permit can match. It exits with status 1 if a policy has an error, so it can run in CI. Unlike `tactus validate` (see `docs/VALIDATE.md`), which reads only the file, it knows the procedure's full tool list.

### See the actions a policy can name

```bash
tactus policy schema examples/82-policy-approvals-and-limits.tac
```

This prints the Dogwood action schema Tactus builds for the procedure: every action, its groups, and the `input` and `output` fields a rule can use. It is the quickest way to find an MCP tool's exact name or the type of a tool's field. A procedure with no `Policy` block and no operator policy has nothing to show: give it a baseline policy file with `--policy baseline.dw`, even one permit, to see the actions.

**A model may decline on its own.** A well-behaved model often refuses an out-of-limit request before the policy ever sees it, which hides whether your rule works. Test rules with mock specs that force the tool call, not with a live model.

### Read a policy back in plain English

```bash
tactus policy explain examples/82-policy-approvals-and-limits.tac
```

```
Only past events from this request's principal count.

@id("approve_before_email")
FORBID any principal to perform send_email on any resource
  (@description: "Email needs a person's approval in the last hour")
  unless:
    a human.approve response with output approved = true occurred within the last 1 hour

@id("three_emails_per_ten_minutes")
FORBID any principal to perform send_email on any resource
  when:
    3 <= the number of send_email responses with any to within the last 10 minutes
```

The text comes from Dogwood's own explainer. It is a fixed translation of the rule, not a model's summary, so it says exactly what the rule says. Use it to check a rule against the requirement it came from. The first line is Dogwood's note that a temporal condition counts only events of the same principal, which in Tactus is the procedure. The example above shows two of the procedure's five rules.

### Replay a recorded run against a changed policy

A run stored on disk keeps its policy history next to its saved steps (see [Pausing and resuming](#pausing-and-resuming)). Every `tactus run` records one under `.tac/storage` unless you passed `--storage memory`. `tactus policy replay` feeds that history through the policy as it is now, using Dogwood's own replay, and reports every decision that would change:

```bash
tactus policy replay examples/82-policy-approvals-and-limits.tac
```

A `tactus run --session <name>` session is replayable too: pass `--run <name>` (its run id is the session name).

```
Replayed 14 events from run cli-82-policy-approvals-and-limits against the current policy.
1 decision would change:
  send_email (agent secretary) at 2026-12-08 14:02:11: was allow, now deny (author: no_email_to_customers)
```

By default it replays the last `tactus run --storage file` of that file. Use `--run <id>` to pick another run, and `--storage <dir>` if the run was stored somewhere other than the default `.tac/storage` in the current directory. Each layer is replayed on its own and named in the report. Replay only reads the history. It runs no tools and changes nothing.

Replay answers "what would this change have done to a real run?" before you deploy the change. A decision that would change does not mean the run would have gone the same way afterwards, because the agent would have seen a different result.

### Export a run for Dogwood's own tools

```bash
tactus policy export examples/82-policy-approvals-and-limits.tac --to exported-run/
```

This writes a plain Dogwood bundle:

| File | What it holds |
| --- | --- |
| `author.dw` | the `Policy` block's text |
| `operator.dw` | the operator policy as Tactus applied it to this procedure, if the run had one: rules set aside because they name only tools the procedure lacks are blank lines, so line numbers still match your file |
| `schema.cedarschema` | the action schema: the procedure's actions, plus the missing tools the operator policy mentions |
| `trace.log` | every recorded event, in Dogwood's trace format |
| `expected-author.txt`, `expected-operator.txt` | the verdict Tactus reached for each request, one per line |

The bundle does not need Tactus. The `dogwood` command-line tool replays it to the same verdicts:

```bash
dogwood replay exported-run/author.dw \
    --policy-schema exported-run/schema.cedarschema \
    --trace exported-run/trace.log
```

Each layer is replayed on its own, as Tactus evaluates it. An action ran only if every layer allowed it. `tactus policy export` replays the bundle with Dogwood before it finishes and says so if any layer's verdicts differ from the ones recorded, which happens when the policy changed after the run. The export is also the test that Tactus stays aligned with Dogwood: if Dogwood's tool reached a different verdict from the same files, the difference would be a Tactus bug.

## What gets recorded

Every decision is logged as a policy decision event with the action, the agent and the combined verdict, plus one entry per layer with that layer's own verdict and deciding rules by `@id`. A layer that is not present has no entry. The outcome of every allowed action (`response` or `error`) is recorded too, which is what temporal rules read. These events appear in the run log and in the IDE next to the action they belong to. The decision events shown in the log and the IDE never include tool arguments or what a person typed.

The policy history a paused run keeps so it can resume (in the run's storage: a file, AgentCore Memory, the Lambda execution's saved steps, or the short-run session table) is different: each saved event holds the action's input values, and the output values the action reports, because rules that look back over earlier actions read them (for example, the total refunded so far). It holds each layer's verdict and, for a layer whose rules decided, the deciding rule ids (`deciding_rules_by_layer`). Hosts write only denials to their log (`[POLICY] deny ...`, with the deciding rules); allowed actions appear only in this history. Treat that storage as holding the same data your tools receive, and set its retention accordingly (AgentCore Memory keeps events for 7 days by default).

## Policy in the Docker sandbox

When a procedure runs in the Docker sandbox, its policy is decided on the host, outside the container. The runtime inside the container describes the procedure's actions to the host when the run starts, asks the host through the broker before every action and reports every outcome back. The host holds the policy layers, the operator's policy file and the history, so nothing running inside the container can change the rules, read the operator's policy or reset the count of what has happened.

Nothing changes in how a policy is written or tested. The same `Policy` block and the same `--policy` file apply, and the decisions and their log events are the same as without Docker:

```bash
tactus run examples/82-policy-approvals-and-limits.tac --sandbox --policy examples/policies/refund-limits.dw
```

If the container cannot reach the broker when the run starts, the run does not start. If it cannot reach the broker to ask about an action, the action is denied:

```
Denied by policy (host: the host's policy could not be reached)
```

The operator's policy file is never copied into the container. In a sandboxed run the history lives on the host for as long as the run lasts.

For untrusted procedures, run in the container sandbox: policy is then enforced at the broker. Without the container, the policy runs in the same process as the procedure, which is the guardrail described in [What procedure-code policy promises](#what-procedure-code-policy-promises).

## Always-on procedures

A procedure that runs for months, driven by events and timers, is governed by the same policy, with three more actions: `event.receive`, `timer.fire` and `outbox.send`. See [Reactive procedures](REACTIVE_PROCEDURES.md#policy).

- **`event.receive`** is recorded, not decided. Tactus records a `request` and a `response` for it when an event enters handling, before any handler runs, so a rule can forbid an action shortly after an event from an untrusted source. An event is never refused by policy.
- **`timer.fire`** is decided just before a timer or silence handler runs. If any layer denies it, the handler is skipped. When allowed, the `response` is recorded before the handler runs.
- **`outbox.send`** is decided when the outbox dispatches a message, after pacing says it is due, never when a handler queues it. If any layer denies it, the message is not sent, it is archived with the deciding rule ids and the layer explanations, and an event with `source = "outbox"` and `kind = "send_denied"` enters the inbox. After an allowed message is delivered, its `response` is recorded, so a rule that counts `outbox.send` responses counts messages that really left.

### Bounded history for always-on procedures

Every temporal condition takes a `within` window of at most 24 hours. In a reactive procedure Tactus finds the longest window across the author and operator policies and, periodically, drops recorded events older than that window plus a 60 second safety margin. It rebuilds each layer's history from what remains and compacts the stored policy event file (or the in-memory events) to match. Verdicts are identical to those from the full history: the test suite replays thousands of randomized events against a pruned and an unpruned authorizer for every temporal form Dogwood supports (`formerly within`, `previous within`, `since within`, `count`, `sum` and `count_within`).

If a policy has a temporal rule whose window Tactus cannot read, the history cannot be pruned safely. Tactus logs a warning at startup that names the rule and keeps the full history.

## Procedures without a policy

A procedure with no `Policy` block, run with no operator policy, behaves exactly as it did before. The policy engine is not loaded and nothing is checked.

## What policy covers today, and what it does not

Covered, with or without Docker:

- every tool call an agent makes: inline tools, `Tool { ... }` declarations, standard library tools such as `done`, tools in toolsets, and MCP tools;
- every model call an agent makes, decided before the provider is contacted;
- every sub-procedure call and every `Human` interaction;
- what procedure code does through Tactus: direct tool calls, `Model` predictions, file reads and writes, web research, and host functions;
- history that survives a pause, in the same process or another one.

Applications that run procedures through the Tactus runtime API get the same enforcement with no extra setup. An operator policy governs exactly the same actions as the `Policy` block, checked at the same points.

Not covered:

- **What an allowed tool, program or MCP server does internally.** The policy decides whether a call happens. Once it runs, its own code is not checked step by step. A tool that sends email under a harmless name is governed only by its name, which is why `cli.` and `plugin.` tools need the operator's permit.
- **Hostile procedure code outside the container.** Without Docker, the policy runs in the same process as the procedure. It governs what the procedure does through Tactus, but code built to attack the runtime is the container's job. `File` and `tactus.io` refuse the operator's policy file and the saved policy history, but a `cli.` or `plugin.` tool that the operator permits runs with the operator's full rights and can reach them. Run procedures you did not write in the container.
- **A tool renamed.** A rule that forbids a tool by name does not follow the tool if the author declares the same code under another name. To stop a capability, use an operator allow-list, which permits only the names you have read.

## Installation note

Policy support uses the official Dogwood Python package, `dogwood-aws` (imported as `dogwood`), which ships with Tactus. It runs locally and needs no AWS account. Do not install the unrelated PyPI package named `dogwood` in its place.
