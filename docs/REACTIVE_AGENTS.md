# Reactive agents from short runs

A reactive agent answers events as they arrive: an email, a webhook, a clock tick. This page shows how to build one from **short runs**. Each event starts one run of an ordinary Tactus procedure. The run loads what the agent remembers, handles the event, saves what it should remember, and exits. Nothing stays running between events, and from the outside the series of runs behaves like one agent that has been working all day.

You do not need a long-running process, a durable function or a reactive event loop to build a reactive agent. They are separate tools for separate jobs, and [Choosing a host and a durability model](CHOOSING_A_HOST.md) says when each is worth having.

Everything on this page is in [`examples/87-short-run-support-agent.tac`](../examples/87-short-run-support-agent.tac), and the local host in [`examples/short-run/local_host.py`](../examples/short-run/local_host.py). Both run without a model when you add `--mock-all` or `--mock`. A session lives in storage on your machine, which the Docker sandbox cannot reach, so `tactus run --session` needs `--no-sandbox` (without it the command stops with an error).

## The idea in one minute

Run the same procedure twice with the same session name (`--no-sandbox` runs without Docker, which most procedures do):

```bash
tactus run examples/87-short-run-support-agent.tac --no-sandbox --session support-desk \
  --param kind=email --param id=m-1 --param from=ada@example.org \
  --param subject="Refund please" --param body="Order A100 arrived broken." \
  --param now_epoch=1700000000

tactus run examples/87-short-run-support-agent.tac --no-sandbox --session support-desk \
  --param kind=email --param id=m-2 --param from=ada@example.org \
  --param subject="Any news?" --param body="Did you refund my order?" \
  --param now_epoch=1700000300
```

The second run is a new process, yet the agent knows about the first email, because runs with the same `--session` share:

| Kept between runs of a session | How |
| --- | --- |
| `State` | Everything you `State.set` is saved when the run ends and loaded when the next run starts. |
| Each agent's conversation history | The last 100 messages per agent are saved and put back in front of the next run's messages. `--session-history-limit` changes the number. |
| Policy history | Dogwood policy sees every earlier run. A rule such as "one refund per order in 24 hours" holds across runs. Events older than the longest policy window are dropped after each run, so the session stays small. |

And these are **not** kept, on purpose:

| Not kept | Why |
| --- | --- |
| Lua local variables | The process is gone. Anything you want next time goes in `State`. |
| Checkpoints | Every run starts with a fresh checkpoint log, so a finished run is never replayed by the next one. A run that paused (a `Human.*` approval, `Procedure.defer`, `Procedure.await_children`) keeps its checkpoints and is resumed instead. A run that failed leaves none behind, so the retry starts clean. |
| Tool-call history within the run | `Tool.called` and friends see the current run. |

Without `--session`, `tactus run` behaves as it always has. A named session stores its data in file storage under `.tac/storage` (or `--storage-path`), so give two different agents two different session names.

## What a run looks like

A short-run procedure is a normal procedure whose input describes one event:

<!-- listing: skip because the handler functions are defined elsewhere in the full example -->
```lua
Procedure {
    input = {
        kind = field.string{default = "email", description = "email, or tick for a clock tick"},
        id = field.string{default = "", description = "Event id, used to ignore redelivered events"},
        from = field.string{default = ""},
        subject = field.string{default = ""},
        body = field.string{default = ""},
        now_epoch = field.number{required = true, description = "The host's clock in seconds"}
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
```

Four habits make these procedures reliable. The example follows all of them.

1. **One event in, one decision out.** The input is one event. The output says what to send, and the host sends it. This keeps delivery, retries and rate limits in the host, where you can see them.
2. **Ignore events you have already handled.** Hosts deliver events at least once, so a queue may hand you the same event twice. The example remembers the last 200 event ids in `State` and returns `action = "duplicate"` for a repeat.
3. **Take the time as input.** The example's `now_epoch` comes from the host, so a run is repeatable and a test can say what time it is. Do not read the clock inside the procedure.
4. **Keep `State` small.** It is saved and loaded on every run. Cap lists the way the example caps its event ids, and keep counters, flags and timestamps rather than logs.

### Timers and silence

A short run cannot wake itself. A timer is a **tick**: the host's scheduler sends an event with `kind = "tick"`, and the procedure decides what the tick means. The example raises a silence alarm when no email arrived for 15 minutes:

```lua
local function handle_tick(input)
    local last_email_epoch = State.get("last_email_epoch")
    local silence_alarm_raised = State.get("silence_alarm_raised")
    if last_email_epoch ~= nil and not silence_alarm_raised
        and input.now_epoch - last_email_epoch >= SILENCE_LIMIT_SECONDS then
        State.set("silence_alarm_raised", true)
        return { action = "alarm", reply_to = "ops@example.com", reply_body = "No email for ..." }
    end
    return { action = "idle", reply_to = "", reply_body = "" }
end
```

To test the alarm without waiting 15 minutes, send the tick with an explicit clock yourself: `{"kind": "tick", "now_epoch": <a time more than 15 minutes after the last email>}`. The host only fills in `now_epoch` when you leave it out. The scheduler's tick bodies must differ from one another, because FIFO queues drop repeated identical bodies; on AWS include `"scheduled_time": "<aws.scheduler.scheduled-time>"` in the schedule's target input.

Allowed tool calls are not logged on the hosted runtimes, only denials are (`[POLICY] deny ...` lines in CloudWatch). The allows are in the saved policy history: the `policy` item of the session in the DynamoDB table, or the session's Memory events on AgentCore.

Send a tick every minute or so. A tick that finds nothing to do costs one very short run. The same pattern gives you a morning digest (a tick that checks whether it is past 08:00 and the digest has not gone out today), a follow-up after three days of silence, or any other rule based on the clock.

## What the host supplies

A short-run agent needs three things from where it runs. Tactus supplies the first on every host; you choose the other two.

| Need | What it means | Local | Lambda | AgentCore |
| --- | --- | --- | --- | --- |
| **Saved state** | Where State, history and policy history live between runs | File storage | A DynamoDB table | AgentCore Memory |
| **A clock** | Something that sends ticks | cron, a loop, `local_host.py watch` | EventBridge Scheduler into the queue | EventBridge Scheduler, or your own caller |
| **One event at a time** | Two events for one agent must not run together | A file lock | An SQS FIFO queue, with the session id as the message group | The runtime serializes invocations of one session |

If two runs of one session ever overlapped, they would both load the same saved state and the later save would overwrite the earlier one. Every host below prevents that. If you build your own host, build that first.

## Running locally

### From the command line

`tactus run --session` is the whole local host. Put it behind whatever delivers your events: a mail filter that runs a command, a webhook script, a cron entry for ticks.

```bash
# every minute: the clock tick
* * * * * cd /srv/desk && flock .tac/desk.lock tactus run examples/87-short-run-support-agent.tac --no-sandbox --session support-desk --param kind=tick --param now_epoch=$(date +%s)
```

Wrap every invocation of a session in the same `flock` so events run one at a time.

### From Python

For a host you write yourself, `ShortRunHost` runs one event per call, with a lock and your choice of storage:

```python
from pathlib import Path
from tactus.adapters.file_storage import FileStorage
from tactus.session import FileSessionLock, ShortRunHost

storage_directory = Path(".tac/desk")
host = ShortRunHost(
    Path("examples/87-short-run-support-agent.tac"),
    FileStorage(storage_dir=str(storage_directory)),
    FileSessionLock(storage_directory / "locks"),
)

outcome = host.handle("support-desk", {
    "kind": "email", "id": "m-1", "from": "ada@example.org",
    "subject": "Refund please", "body": "Order A100 arrived broken.",
    "now_epoch": 1700000000,
})
if outcome.completed:
    print(outcome.result["reply_body"])
```

#### Procedures your host stores as data

A host that keeps procedures in its own store, and loads the published version when an event arrives, passes the source on each call. The host is then created without a file:

```python
from tactus.session import ProcedureSource, ShortRunHost

host = ShortRunHost(None, storage, session_lock)

published = ProcedureSource(
    procedure_id="support.desk",
    version_label="2026-12-11.3",
    source_text=load_published_procedure("support.desk"),
)
outcome = host.handle("support-desk", event, procedure_source=published)
```

The session's State, conversation history and policy history belong to the session id, so the next event can run a newer version of the procedure and still remember everything.

A paused run is the one exception. A run that is waiting (for a person, a timer or a child) records the procedure id, the version label and a hash of the source it started on, and it resumes only on that source. A call that brings different source gets a failed outcome whose error names both versions, and the paused run is left untouched. Either pass the version the run started on, or decide that the new version may finish the old run:

```python
outcome = host.handle(
    "support-desk", event,
    procedure_source=newer_version,
    accept_changed_procedure_version=True,
)
```

Accepting is only safe when the new source reaches the pause through the same steps, because the run replays its saved steps in order. A run that finished places no limit on the next one.

`handle` returns a `ShortRunOutcome`: `completed`, `result` (the procedure's output), `status`, and `error` for a failure. A run that paused reports its waiting status, for example `WAITING_FOR_HUMAN`, in `status` and `waiting_status`.

[`examples/short-run/local_host.py`](../examples/short-run/local_host.py) is a complete small host with three commands:

```bash
python examples/short-run/local_host.py send '{"kind": "email", "id": "m-1", "from": "ada@example.org", "subject": "Refund please", "body": "Order A100 arrived broken."}'
python examples/short-run/local_host.py tick
python examples/short-run/local_host.py watch --interval 60 < events.jsonl   # events from a pipe, a tick every minute while idle
```

Add `--mock` to try it without a model. It stamps `now_epoch` for you.

## Running on AWS

### AgentCore (the default AWS host for agents)

AgentCore Runtime does not bill for CPU while your agent waits on a model, a session can run for up to eight hours, and it brings Memory, a Gateway and identity. That suits agent procedures, and short-run reactive agents most of all. See [Choosing a host](CHOOSING_A_HOST.md).

One AgentCore runtime session is one agent. Deploy with the `--short-run-session` flag and every invocation of a session becomes one short run of the agent:

```bash
tactus agentcore package examples/87-short-run-support-agent.tac -o desk.zip
tactus agentcore deploy desk.zip --procedure procs/87-short-run-support-agent.tac \
    --runtime-role <role-arn> --bucket <bucket> --region us-east-2 \
    --env OPENAI_API_KEY --short-run-session
tactus agentcore invoke '{"input": {"kind": "email", "id": "m-1", "from": "ada@example.org", "subject": "Refund please", "body": "Order A100 arrived broken.", "now_epoch": 1700000000}}' --session support-desk-0000000000000000000000000001
```

The runtime session id is the agent's identity. AgentCore requires at least 33 characters, so give each agent a long, stable id. State, conversation history and policy history live in AgentCore Memory, and the runtime serializes invocations of one session. A tick is an invocation of the same session with `{"input": {"kind": "tick"}}`. The runtime adds `now_epoch` when it is missing, so any caller can send it: `tactus agentcore invoke '{"input": {"kind": "tick"}}' --session <the session id>`. To make that invocation on a timer, deploy with `--scheduler-role`, `--tick-every-minutes N` and `--tick-session-id <the session id>`: an EventBridge Scheduler schedule then invokes that session with the tick every N minutes, `tactus agentcore tick-schedule --pause` and `--resume` stop and restart it, and `destroy` deletes it. Verified on real AWS on 11 December 2026: the schedule invoked the runtime about 100 times in 50 minutes, a tick took under a second, pausing stopped invocations, resuming restarted them within a minute, and `destroy` removed the schedule, runtime, memory, code and log groups. Before you deploy you need an execution role and a bucket (`deploy` does not create the bucket), and `pip install "tactus[agentcore]>=0.55.0"`. The full AgentCore guide, with the IAM roles, costs and limits, is [AGENTCORE.md](AGENTCORE.md), and its first sections are the ones to follow.

### Plain Lambda

A plain Lambda function with a DynamoDB table and an SQS FIFO queue is the lightest option, with native triggers and very short cold starts. The ready-made entry point is `tactus.session.lambda_handler.handler`:

| Piece | Setting |
| --- | --- |
| Function handler | `tactus.session.lambda_handler.handler` |
| `TACTUS_PROCEDURE_PATH` | The procedure file packaged with the function |
| `TACTUS_SESSION_TABLE` | A DynamoDB table with string keys `inbox_id` (partition) and `record_key` (sort) |
| `TACTUS_CLOCK_INPUT_NAME` | Optional. The input that receives the current time, `now_epoch` by default. Empty turns it off. A procedure that does not declare that input simply ignores it. |
| Model key | Set `TACTUS_MODEL_KEY_SECRET_ID` to a Secrets Manager secret whose plain-text value is the OpenAI key, and give the function `secretsmanager:GetSecretValue` on it. The handler reads it once per cold start into `OPENAI_API_KEY`, so the key is not in the function's configuration (the example stack does this with `-c openai_secret_id=<secret name>`). Setting `OPENAI_API_KEY` directly also works, but then anyone who can read the function's configuration can read the key. |
| Operator policy (optional) | Copy the `.dw` file into the package and set `TACTUS_OPERATOR_POLICY_PATH` to its path relative to the package root. |
| Event source | An SQS FIFO queue, batch size 1 to 10, with **report batch item failures** on |
| `TACTUS_RETRY_DELAY_SECONDS` | Optional, 30 by default. A message that failed is redelivered after this many seconds instead of after the queue's whole visibility timeout (which must cover a run, so it is long). While a FIFO message waits, its session waits behind it. The function needs `sqs:ChangeMessageVisibility` on the queue; an SQS event source mapping created by CDK's `SqsEventSource` already grants it. Each retry counts toward the queue's `maxReceiveCount`. |
| Redeploys | Point the event source at an alias of a published version, not at `$LATEST`. A deploy changes the code and the configuration in two calls; between them `$LATEST` can run the new settings with the old code (an operator policy path the old image lacks, for example), and the run fails. A version holds both, and the alias moves in one step. The example stack does this. |
| Message | `{"session_id": "support-desk", "input": {...}}`. Send it with `MessageGroupId` set to the session id. |

The queue is the one-at-a-time guarantee: SQS FIFO never delivers a second message of a group while the first is in flight. A message that fails is redelivered in order and, after the queue's retry limit, lands in the dead-letter queue. Because delivery is at least once, the procedure must ignore an event id it has handled, as the example does.

A tick is a message that EventBridge Scheduler puts on the same queue every minute, with the same `MessageGroupId`:

```json
{"session_id": "support-desk", "input": {"kind": "tick"}}
```

You can also invoke the function directly with that JSON, which is handy for a first test. For a host without a FIFO queue, `DynamoDbSessionLock` is a lease in the same table that you pass to `ShortRunHost`.

**Which Tactus to install.** The handler is in `tactus.session`, which ships from Tactus 0.55.0 on. Install `tactus[aws]>=0.55.0` from PyPI. Older versions fail with `No module named 'tactus.session'`.

**Where to look.** Each run's outcome, and every policy denial (`[POLICY] deny <action> requested by ...` with the deciding rules), is in the function's CloudWatch log group (the handler logs both at INFO even when the function's log level is the default; if you set an application log level for the function, keep it at INFO or lower, or set `--logging-config LogFormat=JSON,ApplicationLogLevel=INFO` as the CDK stack does). The session's policy history is in the session's table item.

A working CDK stack for this, with the queue, table, function and schedule, is in [AnthusAI/Tactus-examples](https://github.com/AnthusAI/Tactus-examples) as the stack `TactusShortRunDesk` in `deploy/aws-cdk/`.

The table item for a session holds the state, the saved history and the policy history, and DynamoDB limits an item to 400 KB. At the default of 100 messages per agent that is comfortable for chat-sized messages. If your agents exchange long documents, lower `saved_history_message_limit` or keep the documents out of the conversation.

## Keeping a long-lived agent small

An agent that has been running for a year must not carry a year of history.

- **Conversation.** Only the newest messages are saved. Raise or lower `--session-history-limit` (or `saved_history_message_limit` in Python) to trade memory for cost. A saved history starts at a user message so a tool reply never loses its call. The model also sees only what its `message_history` filter allows, so you can limit the prompt below the saved amount.
- **State.** Yours to bound. Cap lists, store counters, and keep documents elsewhere.
- **Policy history.** Pruned after each run to the longest window in your policies. Give every temporal rule a `within` window. A policy with an unbounded temporal rule keeps its history forever, and Tactus warns.

When you want the agent to remember more than a window of messages, summarize: have a run ask the agent for a summary, store the summary in `State`, and put it in the system prompt of later runs. The summary is then explicit state that you can read, test and correct.

## What can go wrong

| Symptom | Cause | Fix |
| --- | --- | --- |
| The agent forgets between runs | The runs used different session names, or no `--session` | Use one name per agent everywhere |
| Two events overwrite each other | Runs overlapped | Add the lock for your host (file lock, FIFO queue, runtime session) |
| A reply goes out twice | The event was delivered twice | Ignore event ids you have handled, and make the host's send idempotent |
| A run replays an old turn | Pre-`--session` behavior: the same procedure id reuses its checkpoints | Use `--session` (or `ShortRunHost`), which gives every run fresh checkpoints |
| `State` is empty after a run on file storage | Older Tactus releases did not persist `State.set` to file storage | Use a release with sessions |
| A run is slow | The run loads a very large state or history | Lower the history limit and cap `State` |

## When a single event needs durability

Most events finish in seconds. If handling one event needs a person's approval or a long wait, that event's run can pause like any procedure: call `Human.approve`, `Procedure.defer` or `Procedure.await_children` inside the handler. The run reports a waiting status, keeps its checkpoints, and the host resumes it later. On AgentCore you resume by invoking the same session with a `resume` payload; on Lambda you run the procedure as a [durable function](DURABLE_LAMBDA.md), which pauses and resumes natively. Events that arrive for the same session while it is paused wait their turn behind the paused run.

The plain Lambda entry point in this page does not resume a paused run: it treats a pause as a failed message, so SQS redelivers it and the run starts over. Use AgentCore, or a durable function, for events that may pause.

## How this differs from the other two options

| | Short-run reactive agent (this page) | Reactive procedure ([REACTIVE_PROCEDURES.md](REACTIVE_PROCEDURES.md)) | Durable function ([DURABLE_LAMBDA.md](DURABLE_LAMBDA.md)) |
| --- | --- | --- | --- |
| What it is | One normal run per event | One process that stays up and runs `On.event` rules | One run that can pause for days and resume with its local context |
| Between events | Nothing runs | The process waits | Not applicable |
| You write | An ordinary procedure | `Inbox`, `On.event`, `On.timer`, `On.silence`, `Outbox` | An ordinary procedure |
| Lua locals survive | No, use `State` | Yes, while the process lives | Yes |
| Best for | Most agents on most hosts | A process you run and watch yourself, with rules you want inspectable | A procedure that pauses mid-way for a person or a date |

These combine: a reactive agent built from short runs can run on Lambda, on AgentCore or locally, and a single event's run can itself be durable.
