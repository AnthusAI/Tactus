# Sandbox Policy

Every privileged action a sandboxed procedure takes goes through the host-side
broker: model calls, host tool calls, MCP tool calls and, with the egress
gateway, outbound HTTP requests. The broker checks each of them against **one
policy** before it acts, records the decision, and tells the caller which rule
refused it.

**No policy file means no change.** Without a policy file the broker uses the
built-in default policy, which reproduces what the broker did before policies
existed: host tools outside the broker's allow list are refused and everything
else is permitted. You can upgrade Tactus and write a policy later.

Policy applies to sandboxed runs, because it is enforced by the sandbox broker.
A run with `--no-sandbox` has no broker and no policy enforcement.

## Contents

1. [A worked example in five minutes](#a-worked-example-in-five-minutes)
2. [Turning a policy on](#turning-a-policy-on)
3. [Actions, resources and context](#actions-resources-and-context)
4. [The built-in engine](#the-built-in-engine)
5. [Denials](#denials) and [decision events](#decision-events)
6. [The Cedar engine (optional)](#the-cedar-engine-optional)
7. [History-aware rules](#history-aware-rules): rate caps, order-dependent rules, checkpoint and resume
8. [Recipes](#recipes) and [troubleshooting](#troubleshooting)
9. [Writing your own engine](#writing-your-own-engine)

The example policies used on this page are in
[`examples/policies/`](../examples/policies/), and the test suite checks that
each one validates.

## A worked example in five minutes

This walks through forbidding one host tool for one procedure and seeing what
happens. It uses `examples/63-host-tools-via-broker.tac`, which calls the
broker's built-in `host.ping` tool:

```lua
local result = Host.call("host.ping", {value = 1})
```

**1. Run it with no policy.** Nothing has changed from earlier releases:

```bash
tactus sandbox rebuild --force
tactus run examples/63-host-tools-via-broker.tac --sandbox
```

The procedure completes with `ok = true`. Behind the scenes the broker made one
policy decision, a permit by the built-in default policy
(`builtin.default-permit`), and recorded it as a `policy.decision` event.

**2. Write a policy.** [`examples/policies/forbid-host-ping.yaml`](../examples/policies/forbid-host-ping.yaml):

```yaml
version: 1
rules:
  - id: no-host-ping
    effect: forbid
    description: This procedure is not allowed to ping the host
    action: tool.call
    resource: {tool: host.ping}
```

One rule: forbid the `tool.call` action when the tool is `host.ping`. Everything
else stays permitted, because the default is `permit`.

**3. Check it without running anything:**

```bash
tactus sandbox validate-policy examples/policies/forbid-host-ping.yaml
```

```
Policy is valid (examples/policies/forbid-host-ping.yaml, engine: builtin)
```

**4. Run with the policy:**

```bash
tactus run examples/63-host-tools-via-broker.tac --sandbox \
  --sandbox-policy examples/policies/forbid-host-ping.yaml
```

The `Host.call` fails inside the procedure. The host tool never runs, and the
error the procedure (and any agent driving it) sees names the rule:

```
tool.call on host.ping denied by policy rule 'no-host-ping': This procedure is not allowed to ping the host
```

The host logs the same denial as a warning, and the run's event stream holds a
`policy.decision` event with `decision: deny` and `rule_id: no-host-ping`.

**5. Make it permanent.** Put the path in the procedure's sidecar config (or a
project config) instead of passing a flag each time:

```yaml
# examples/63-host-tools-via-broker.tac.yml
sandbox:
  policy_file: examples/policies/forbid-host-ping.yaml
```

**6. Break it on purpose.** Change `effect: forbid` to `effect: block` and
validate again:

```
Invalid policy: examples/policies/forbid-host-ping.yaml:3 (rules[0]): effect must be one of permit, forbid
```

A run with that file stops before the container starts, with the same message.
A typo never results in a run with no policy.

From here, [`examples/policies/allow-list.yaml`](../examples/policies/allow-list.yaml)
shows the opposite style, deny by default with a short list of what is allowed,
and [`examples/policies/cedar-rate-cap.yaml`](../examples/policies/cedar-rate-cap.yaml)
shows a Cedar policy with a rate cap and an order-dependent rule.

## Turning a policy on

Point the sandbox at a policy file in any configuration file (user, project or
sidecar):

```yaml
sandbox:
  policy_file: ./sandbox-policy.yaml
```

or for one run:

```bash
tactus run procedure.tac --sandbox-policy ./sandbox-policy.yaml
```

Check a policy without running anything:

```bash
tactus sandbox validate-policy ./sandbox-policy.yaml
```

A relative `policy_file` path is resolved from the directory you run `tactus`
from. The `--sandbox-policy` flag wins over any configuration file.

A policy that does not validate stops the run before the procedure executes.
The error names the file and line of the problem. There is no fallback to "no
policy".

## Actions, resources and context

Policies are written against a small, stable vocabulary. It maps one to one onto
Cedar's principal, action, resource and context.

| Action | Checked when | Resource type | Resource attributes |
|---|---|---|---|
| `llm.chat` | an agent takes a model turn | `Model` | `provider`, `model` |
| `tool.call` | a host tool runs in the broker | `Tool` | `tool` |
| `mcp.call_tool` | a broker-hosted MCP tool runs | `McpTool` | `server`, `tool` |
| `egress.request` | sandboxed code sends an HTTP request through the egress gateway | `Destination` | `destination`, `host`, `method`, `path` |

The principal is the procedure (type `Procedure`, named after the procedure
file). The context carries:

- `run_id`: the run's identifier
- `argument_names`: the names of the call's arguments (never their values)
- `history`: the history facts the policy file declares (see below)

`mcp.list_tools`, `events.emit` and `control.request` are not privileged actions
and are not checked.

## The built-in engine

The built-in engine ships with Tactus core and needs no extra packages.

```yaml
version: 1
engine: builtin        # the default
default: permit        # what happens when no rule matches: permit (default) or deny

rules:
  - id: no-shell-tools
    effect: forbid
    description: This procedure never needs a shell
    action: tool.call
    resource: {tool: "shell.*"}

  - id: read-only-filesystem
    effect: forbid
    description: The filesystem server is read only for this procedure
    action: mcp.call_tool
    resource: {server: filesystem, tool: "write_*"}

  - id: small-models-only
    effect: forbid
    description: Use the small model tier
    action: llm.chat
    resource: {model: "gpt-4o"}
```

How rules combine:

1. The broker's host tool allow list applies first. A host tool the broker does
   not have cannot be permitted into existence by a rule.
2. If any `forbid` rule matches, the action is denied by that rule. Forbid
   always wins over permit, whatever the order.
3. Otherwise, if any `permit` rule matches, the action is permitted by it.
4. Otherwise the file's `default` decides.

A rule matches when its `action` (one name, a list, or `"*"`) includes the
action and every attribute pattern in `resource` matches. Patterns are shell
style globs (`*`, `?`, `[abc]`). HTTP methods match case-insensitively. An
attribute a rule does not mention matches anything.

For an allow list, set `default: deny` and write `permit` rules for what is
allowed.

## Denials

A denied call never reaches the model, tool or destination. The caller gets an
error of type `PolicyDenied` that carries the rule:

```json
{
  "type": "PolicyDenied",
  "message": "tool.call on shell.exec denied by policy rule 'no-shell-tools': This procedure never needs a shell",
  "rule_id": "no-shell-tools",
  "rule_description": "This procedure never needs a shell",
  "action": "tool.call",
  "resource": "shell.exec"
}
```

Inside the procedure the call fails with an error whose message is the one
above, and that message reaches the agent, so it can adapt instead of retrying. Write the
description for that reader. At the egress gateway a denial is an HTTP 403
response with the same fields.

Host tools refused by the built-in allow list keep their old error type,
`ToolNotAllowed`, so existing callers see no change. The error now also carries
`rule_id: builtin.host-tool-allow-list`.

If the engine itself fails, the action is denied by the rule
`policy.engine-error`. A broken engine never lets an action through.

## Decision events

Every decision, permit or deny, is recorded as a `policy.decision` event in the
run's event stream (the IDE shows these, and any `event_handler` receives them):

```json
{
  "event_type": "policy.decision",
  "action": "tool.call",
  "resource": {"type": "Tool", "id": "host.echo", "attributes": {"tool": "host.echo"}},
  "decision": "permit",
  "rule_id": "builtin.default-permit",
  "rule_description": "No rule matched; the policy default permits",
  "engine": "builtin",
  "run_id": "...",
  "broker_request_id": "...",
  "procedure_id": "my_procedure",
  "timestamp": "..."
}
```

Denials are also logged at warning level on the host, so they show on the
command line.

Rule identifiers the built-in engine uses by itself:

| Rule id | Meaning |
|---|---|
| `builtin.host-tool-allow-list` | the host tool is not registered with the broker |
| `builtin.default-permit` | no rule matched and the default is permit |
| `builtin.default-deny` | no rule matched and the default is deny |
| `policy.engine-error` | the engine failed, so the action was denied |

## The Cedar engine (optional)

For conditions the built-in rules cannot express, write policy in
[Cedar](https://www.cedarpolicy.com/). Cedar is open source (Apache 2.0) and
evaluates in-process. It needs no service and no cloud account. It is an
optional extra, so core Tactus never depends on it:

```bash
pip install "tactus[cedar]"
```

Select it in the policy file, with policies inline or in a `.cedar` file next to
the policy file:

```yaml
engine: cedar
cedar:
  policy_file: sandbox.cedar     # or: policies: |  <inline Cedar>
```

```cedar
@id("tools-allowed")
permit(principal, action == Action::"tool.call", resource);

@id("models-allowed")
permit(principal, action == Action::"llm.chat", resource)
  when { resource.provider == "openai" };

@id("no-path-arguments-to-fs")
@description("Filesystem tools may not be given explicit paths")
forbid(principal, action == Action::"tool.call", resource)
  when { resource.tool like "fs.*" && context.argument_names.contains("path") };
```

Things to know:

- Cedar denies anything no `permit` allows. Write permits for every action kind
  the procedure uses, including `llm.chat`. A request no permit allows is denied
  by `cedar.default-deny`.
- `@id("...")` names the rule in denials and events, and `@description("...")`
  is the text the agent sees. Without `@id`, Cedar's generated name
  (`policy0`, ...) is used.
- The host tool allow list still applies first, as with the built-in engine.
- Policies are validated against the Tactus schema when the run starts. A
  policy that names an unknown action, entity type, attribute or history fact
  stops the run.
- Selecting `engine: cedar` without the extra installed stops the run with a
  message that names `tactus[cedar]`.

Print the schema your policies are validated against, including the history
facts a policy file declares (this needs no Cedar installation):

```bash
tactus sandbox policy-schema ./sandbox-policy.yaml
```

```cedar
entity Procedure;
entity Model {provider: String, model: String};
entity Tool {tool: String};
entity McpTool {server: String, tool: String};
entity Destination {destination: String, host: String, method: String, path: String};
type RequestContext = {run_id: String, argument_names: Set<String>, history: {...}};
action "llm.chat" appliesTo { principal: [Procedure], resource: [Model], context: RequestContext };
action "tool.call" appliesTo { principal: [Procedure], resource: [Tool], context: RequestContext };
action "mcp.call_tool" appliesTo { principal: [Procedure], resource: [McpTool], context: RequestContext };
action "egress.request" appliesTo { principal: [Procedure], resource: [Destination], context: RequestContext };
```

## History-aware rules

Some rules depend on what the run has already done: "at most three posts to
Slack every ten minutes", or "no outbound posts once secrets were read". The
broker records the outcome of every action it decides, and the policy file
declares named **history facts** computed from that record. Facts are handed to
the engine in `context.history`.

```yaml
history:
  counts:
    slack_posts_last_ten_minutes:     # a Long: matching successful actions in the window
      action: egress.request
      resource: {destination: slack, method: POST}
      window_seconds: 600             # leave out to count over the whole run
  once:
    secrets_read:                     # a Bool: has a matching action succeeded in this run?
      action: tool.call
      resource: {tool: read_secrets}
```

Facts use the same `action` and `resource` matching as built-in rules. Fact
names must be identifiers. Today history facts are read by Cedar policies.

What counts:

- Only actions that **completed successfully** count. A denied attempt does not
  use up a quota, and neither does a call the model, tool or destination
  answered with an error.
- Counts include only actions inside the window, so a capped action becomes
  possible again once older successes age out.

### A rate cap

Write the cap as a `forbid`, so the denial names your rule:

```yaml
engine: cedar
history:
  counts:
    slack_posts_last_ten_minutes:
      action: egress.request
      resource: {destination: slack, method: POST}
      window_seconds: 600
cedar:
  policies: |
    @id("egress-allowed")
    permit(principal, action == Action::"egress.request", resource);

    @id("slack-post-cap")
    @description("At most 3 Slack posts per 10 minutes")
    forbid(principal, action == Action::"egress.request", resource)
      when { resource.destination == "slack" && resource.method == "POST"
             && context.history.slack_posts_last_ten_minutes >= 3 };
```

### An order-dependent rule

```yaml
engine: cedar
history:
  once:
    secrets_read:
      action: tool.call
      resource: {tool: read_secrets}
cedar:
  policies: |
    @id("everything-allowed")
    permit(principal, action, resource);

    @id("no-exfiltration-after-secrets")
    @description("No outbound posts once secrets were read")
    forbid(principal, action == Action::"egress.request", resource)
      when { resource.method == "POST" && context.history.secrets_read };
```

### Across checkpoint and resume

History is kept per run and saved under `sandbox.policy_history_directory`
(default `~/.tactus/policy-history`) whenever a policy declares history facts.
When a durable procedure suspends, for example for human approval, and later
resumes with the same run id, the broker reloads the run's history before the
first decision, so a quota that was used up stays used up.

Replay never counts an action twice. Steps that completed before a checkpoint
replay from the checkpoint and do not reach the broker, and every history entry
carries the broker request id, so rebuilding history keeps one entry per
request. Set `policy_history_directory: null` to keep history in memory only, in
which case limits reset when the broker restarts.

Policies without history facts write nothing to disk.

## Recipes

**Forbid one tool, allow everything else** (default `permit`, one forbid):
see [`forbid-host-ping.yaml`](../examples/policies/forbid-host-ping.yaml).

**Allow only what a procedure needs** (default `deny`, a few permits). Remember
to permit `llm.chat` if the procedure has agents:

```yaml
version: 1
default: deny
rules:
  - id: models
    effect: permit
    description: Agents may use the small OpenAI models
    action: llm.chat
    resource: {provider: openai, model: "gpt-4o-mini*"}
  - id: echo-only
    effect: permit
    description: The only host tool this procedure needs is host.echo
    action: tool.call
    resource: {tool: host.echo}
  - id: read-only-files
    effect: permit
    description: The filesystem MCP server may only be read
    action: mcp.call_tool
    resource: {server: filesystem, tool: "read_*"}
```

**Pin agents to a model tier:**

```yaml
rules:
  - id: no-large-models
    effect: forbid
    description: Use gpt-4o-mini; larger models are not budgeted for this procedure
    action: llm.chat
    resource: {model: "gpt-4o"}
```

**Make an MCP server read only:**

```yaml
rules:
  - id: read-only-github
    effect: forbid
    description: This procedure may read GitHub but not change it
    action: mcp.call_tool
    resource: {server: github, tool: "create_*"}
```

**One rule over several actions:** `action` takes a list, or `"*"` for all four.

**Cap Slack posts and block exfiltration after reading secrets** (Cedar):
see [`cedar-rate-cap.yaml`](../examples/policies/cedar-rate-cap.yaml) and
[`cedar-rate-cap.cedar`](../examples/policies/cedar-rate-cap.cedar), explained
under [History-aware rules](#history-aware-rules).

## Troubleshooting

| You see | Why | What to do |
|---|---|---|
| `Invalid policy: <file>:<line> (...)` | the policy file has an error at that line | fix it; `tactus sandbox validate-policy` checks it again without running |
| `unknown action 'x'. Valid actions: ...` | a rule names an action Tactus does not define | use one of `llm.chat`, `tool.call`, `mcp.call_tool`, `egress.request` |
| `unknown resource attribute 'x'` | the attribute does not belong to the rule's action | see the table under [Actions, resources and context](#actions-resources-and-context) |
| `policy engine 'cedar' is not installed. Install it with: pip install 'tactus[cedar]'` | `engine: cedar` without the extra | install the extra |
| every model call denied by `cedar.default-deny` | Cedar denies anything no permit allows | add a `permit` for `llm.chat` |
| `ToolNotAllowed` with `rule_id: builtin.host-tool-allow-list` | the host tool is not registered with the broker | no policy can allow it; register the tool with the broker |
| a policy seems to have no effect | the run is not sandboxed (`--no-sandbox`), so there is no broker to enforce it | the CLI prints a `[POLICY]` warning in this case; run in the sandbox |
| a rate cap resets after the broker restarts | `policy_history_directory` is `null` | leave it at the default to persist history per run |

## Writing your own engine

Engines implement `tactus.policy.PolicyEngine` (one method, `decide`, which
takes a `PolicyRequest` and returns a `PolicyDecision` with a rule id and
description) and register a factory under the `tactus.policy_engines` entry
point group:

```toml
[project.entry-points."tactus.policy_engines"]
my_engine = "my_package.engine:create_my_engine"
```

The factory receives the parsed policy file and the broker's host tool names.
A policy file selects it with `engine: my_engine`, and the engine reads its own
settings from the `my_engine:` section. Core Tactus never imports an optional
engine.

## Related

- [Sandboxing & Security](SANDBOXING.md): the sandbox layers and threat model
- [Configuration](CONFIGURATION.md): where `sandbox.policy_file` can be set
- [Tools](TOOLS.md): host tools and broker-hosted MCP tools
