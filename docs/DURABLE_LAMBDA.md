# Running a Procedure as an AWS Lambda Durable Function

> **Short runs on Amazon Bedrock AgentCore are the supported way to run Tactus procedures on AWS** (decided 11 December 2026). Start with [AGENTCORE.md](AGENTCORE.md) and [Choosing a host and a durability model](CHOOSING_A_HOST.md). This page is for one narrower job: a single run that must stop partway through, keep its local context, and continue days later. A durable function does that natively.
>
> **Durability is about one run pausing and resuming. It is not what makes an agent reactive.** An agent that reacts to events over time is built from short runs, with no function that stays alive: see [Reactive agents from short runs](REACTIVE_AGENTS.md).

A Tactus procedure that waits for a person, waits for a date, or simply runs for a long time can run as an [AWS Lambda durable function](https://docs.aws.amazon.com/lambda/latest/dg/durable-functions.html). You do not change the procedure to do this. Finished steps are saved, so when the function is paused and later resumed, they are not run again. While the function waits, no compute is billed.

This page is written for procedure authors and operators. It describes how the feature works from the outside: what you write, what you deploy, and what you can rely on.

## Status

The adapter described on this page is built. It runs procedures with human approvals, timed waits and child waits locally under the SDK's test runner, and the example stack deploys it.

| Part | State |
| --- | --- |
| The procedure side: [`examples/85-durable-long-running.tac`](../examples/85-durable-long-running.tac) and its specifications | Done. Runs locally with `tactus test --mock`. |
| This page | Done. |
| The adapter in `tactus.adapters.aws_durable`: checkpointed steps and `Procedure.run` sub-procedures (saved steps and child contexts), the 1 MB step-result check, and replay tests that run locally without AWS credentials | Done . |
| The mapping of `Human.*`, `Procedure.defer` and `Procedure.await_children` onto durable callbacks, waits and invokes | Done , with local replay tests for callback success and timeout, response schema checks, timed waits, continuation conflicts, and all/any child waits. An approval notice carrying the `callback_id` goes to a pluggable `ApprovalDispatcher` (it logs by default and takes your own handlers). The example stack's approval endpoint forwards answers to the callback (see below). |
| Policy history stored and restored across pauses on Lambda | Done . The history each saved step recorded is saved with that step's result and put back, with its original timestamps, when the step is replayed. The policy layer fingerprints are saved in their own step. Resuming under a changed policy fails closed unless `accept_changed_policy` is set, and it must be set again on every later resume. Replay tests with a pause of hours run locally. The policy behavior itself is described in [Pausing and resuming](POLICY.md#pausing-and-resuming). |
| The `tactus[aws-durable]` extra | Done. Installs the durable execution SDK; base Tactus never imports it. |
| The CDK stack and the approval endpoint (`deploy/aws-cdk/` in [AnthusAI/Tactus-examples](https://github.com/AnthusAI/Tactus-examples)) | Built  and run on real AWS (us-east-2, 9 December 2026): deploy, invoke through the `live` alias, approval through the endpoint, the timed wait, and the callback timeout all worked. The drafting agent step with a real model also ran once and was not repeated on replay. Not yet run on AWS: executions that last for days. See the stack's README for the exact list. |
| `tactus.adapters.aws_durable.lambda_handler`, the ready-made Lambda entry point | Done . |
| Reactive procedures as a durable function: `reactive_lambda_handler`, the inbox store, the idle wait, the outbox sink and the forwarder helper | Done . Runs locally under the SDK test runner against an in-memory store and a fake DynamoDB table. The CDK stack that deploys it (`TactusEventDrivenDesk` in Tactus-examples) is the other half; it was run on real AWS on 9 and 10 December 2026, including policy denials at dispatch time. See [Reactive procedures on Lambda](#reactive-procedures-on-lambda). |

## What stays the same

The `.tac` file has no AWS in it. There is no Lambda primitive, no callback primitive, no AWS import, and no configuration of the function inside the procedure. The same file runs from the command line, in a worker, and as a durable function. Take a look at [`examples/85-durable-long-running.tac`](../examples/85-durable-long-running.tac):

<!-- listing: skip because it excerpts the full example, whose agents are declared above the excerpt -->
```lua
Procedure {
    input = {
        topic = field.string{required = true},
        cooling_off_until = field.string{default = "2030-01-01T00:00:00Z"}
    },
    output = {
        approved = field.boolean{required = true},
        announcement = field.string{required = true}
    },
    function(input)
        local draft_turn = drafter({message = "Draft a two sentence announcement about: " .. input.topic})
        local draft = tostring(draft_turn.output)

        local approved = Human.approve({
            message = "Publish this announcement? " .. draft,
            timeout = 86400,
            default = false
        })

        if not approved then
            return { approved = false, announcement = "" }
        end

        Procedure.defer({
            key = "cooling-off",
            resume_at = input.cooling_off_until,
            reason = "wait out the cooling-off period before publishing"
        })

        return { approved = true, announcement = draft }
    end
}
```

It has three steps that matter: an agent turn, a person's approval with a one-day timeout, and a timed wait. Run its specifications, with no model and no AWS account, to see the behavior it promises:

```bash
tactus test examples/85-durable-long-running.tac --mock
```

The example file lives in the Tactus repository, not in the installed package, so run this from a clone (`git clone https://github.com/AnthusAI/Tactus && cd Tactus`). To run the procedure itself on your machine, `tactus run examples/85-durable-long-running.tac --param topic="the 2.0 release" --no-sandbox` asks for the approval at the terminal and then reports the timed wait. This needs a working OpenAI key for the drafting turn. Run it again with `--storage file` and the finished steps are not run again.

The specifications cover the pause for approval, the resume, and the rejection path. The mock runner has no step for the timed wait, so the example gives `cooling_off_until` a date in the past in the approval scenario, which makes the wait finish at once.

## How the host behaves

On Lambda, the handler runs your procedure inside a durable execution. Each thing that can pause or that must not happen twice maps onto one durable operation.

| In the procedure | On Lambda |
| --- | --- |
| An agent turn, a model call, a tool call (any checkpointed step) | A saved step. When the function resumes, the saved result is returned and the turn is not run again, so the model is not called again and tools do not fire again. |
| `Human.approve`, `input`, `review`, `select`, `multiple`, `escalate`, and custom interactions | A durable callback. The function creates a callback, sends its `callback_id` to the approval channel, and suspends. It resumes when something completes the callback. The `timeout` option becomes the callback timeout. |
| `Procedure.defer({ key, resume_at, reason })` | A durable wait until `resume_at`. The function suspends for the remaining time and continues afterwards. If `resume_at` has already passed it continues immediately. |
| `Procedure.await_children({ children, mode })` | A durable wait on child executions, until all of them (`"all"`) or any one of them (`"any"`) are finished. The result is the normalized child snapshots described in [Durability](DURABILITY.md#waiting-for-host-managed-external-children). |
| `Procedure.run` of an in-process sub-procedure | A child context. The sub-procedure is replayed with its parent, and its body is not run again once it has finished. |
| Dogwood policy history | Saved with the run and restored on resume. See below. |

### Checkpoints and replay

A durable function does not keep a process alive while it waits. When it resumes, the handler starts your procedure from the top, and every durable operation that already finished returns its saved result without doing the work again. Code between operations runs again, which is why the rules in [Durability](DURABILITY.md) apply: put anything non-deterministic (time, random numbers, outside calls) inside a checkpointed step, and let steps return the same result when replayed.

In the example, after the person approves, the drafting turn is not run again. The draft the person approved is the draft that is published.

### Human interactions

When the procedure reaches `Human.approve`, the function suspends and the handler sends a message to the approval channel. The message carries the `callback_id`, the message text, and the context. Delivering it is the job of the deployment, not of the procedure (the example stack uses an HTTP endpoint, see below).

Completing the callback resumes the function with the person's answer. If nobody answers before the `timeout`, the function resumes with the `default` you gave, which for `Human.approve` is `false` unless you say otherwise. A callback completes once. Completing it again does not run anything again.

The callback result is JSON. It is the answer itself (`true`, `"blue"`, an object), or an object whose `value` key holds the answer. For an approval, `{"approved": true}` also works. If the interaction declared a `response_schema`, an answer that does not match it fails the execution with a message naming the schema problem. In code, `build_default_operation_registry(approval_dispatcher=...)` takes an `ApprovalDispatcher`; add handlers to it to deliver the `ApprovalNotice` (callback id, action key, message, options, response schema, expiry) to your own channel.

### Timed waits

`Procedure.defer` takes a stable `key`, a timezone-aware ISO-8601 `resume_at`, and a `reason`. The first call records them. If the function is replayed with a different `key` or `resume_at`, it fails closed with a scheduled continuation conflict error, rather than quietly waiting for a different time. Pick keys that do not change from run to run, and derive `resume_at` from your input or from a checkpointed step so that it is the same on replay.

### Sub-procedures and children

An in-process sub-procedure called with `Procedure.run` before a pause is not run again after the resume. Its saved result is used.

`Procedure.await_children` is for children that run as their own durable executions. The function suspends until the children you asked for are finished, then continues with their results. Each child reference needs an `id`, which names the durable function to invoke unless the reference has a `function_name`; an optional `payload` is the child's input. Children are invoked concurrently. A failed child counts as finished, with `status = "failed"`. In `"any"` mode, children that are not finished when one finishes are returned as `terminal = false`, `status = "pending"`.

### Policy across pauses

The policy history is saved with the run and restored when it resumes. A daily limit on emails still counts the emails sent before an approval that took hours, and the earlier events keep the times they were recorded, not the time of the resume. The behavior is the same as on any other host, described in [Pausing and resuming](POLICY.md#pausing-and-resuming).

If the author or operator policy has changed while the run was paused, the resume fails with a policy-changed error, unless the operator resumes it on purpose with `accept_changed_policy` set. The policy history needs no database; it is part of the saved run.

**A redeploy does not change the policy of runs already in flight.** That check only catches a policy that changes within one function version. A durable execution is pinned to the version it started on, and the policy is part of that version (the `.tac` file and the operator policy file are baked into the code). When you deploy a tighter policy and move the alias, a run that is paused on the old version resumes on the old version, under the old policy, and finishes there, possibly days later. In the acceptance test, a run started before a refund cap was added approved a refund of 900 after the redeploy that the new cap denies.

So, after you tighten a policy, list the runs still in flight and decide what to do with those on older versions:

```bash
tactus durable runs --function <function name> --alias live --region us-east-2
tactus durable stop-runs --function <function name> --older-than-alias --region us-east-2
```

`runs` shows every running or paused execution, the version it will resume on, and whether that is the alias's current version. `stop-runs --older-than-alias` stops the others (it asks first; pass `--yes` in scripts, or `--execution <name>` to stop one). A stopped execution does not resume; start a new one on the alias if the work still has to be done. The commands need `lambda:GetAlias`, `lambda:ListDurableExecutionsByFunction` and `lambda:StopDurableExecution`.

While a run is paused on an old version, CloudFormation cannot delete that version, so a CDK redeploy waits in `UPDATE_COMPLETE_CLEANUP_IN_PROGRESS` until the run ends. Stopping the old runs also lets the deploy finish.

## Reactive procedures on Lambda

> **This is a demonstration, not a supported way to run a reactive agent.** One durable execution has a limited life (see [Ceilings](#ceilings)), it is pinned to the code and policy it started on, and its `State` does not carry over to the next execution. Rollover into a successor execution is not planned. Build a reactive agent on AWS from short runs on AgentCore: [REACTIVE_AGENTS.md](REACTIVE_AGENTS.md).

A reactive procedure ([REACTIVE_PROCEDURES.md](REACTIVE_PROCEDURES.md)) is a procedure that never returns: it waits for events and timers. The unchanged file [`examples/86-reactive-refund-desk.tac`](../examples/86-reactive-refund-desk.tac) runs as one long-lived durable execution, and it costs nothing while it waits. Nothing in the `.tac` file mentions AWS.

```
SQS + EventBridge --> forwarder Lambda --(1) put event--> DynamoDB inbox table
                                         \--(2) read the idle execution's callback id
                                          \--(3) SendDurableExecutionCallbackSuccess
                                                         |
                          reactive durable function <----+   (suspended, no compute billed)
                                  |
                                  +--> policy-checked Outbox messages --> SQS outbound queue
```

### Pieces in `tactus.adapters.aws_durable`

| Piece | Role |
| --- | --- |
| `reactive_lambda_handler.handler` | The Lambda entry point, configured from environment variables. |
| `create_reactive_durable_handler(path_or_source, store=..., sink=...)` | The same thing built in code, for your own handler. |
| `DurableInboxStore` and `DurableOutboxStore` (protocols) | What the external durable store must do. |
| `InMemoryReactiveStore` | Implements both, for tests and local runs. |
| `DynamoDbReactiveStore(table, inbox_id)` | Implements both over one DynamoDB table. Takes any boto3-style `Table` object, so tests need no AWS. |
| `DurableInbox`, `StoreBackedOutbox` | The `EventInbox` and `EventOutbox` protocols of the local runtime, over a store. |
| `DurableOutboundSink` (protocol), `SqsOutboundSink(sqs_client, queue_url, fifo_queue=False)`, `CallableOutboundSink` | Where dispatched messages go. |
| `InboxForwarder(store, complete_callback, dedupe_by=..., accepted_sources=...)`, `lambda_callback_completer(lambda_client)` | What the forwarder Lambda calls for each incoming event. |

### How the execution runs

The durable function runs the procedure's rules in a loop. Every pass of the loop is a few durable operations:

1. **Observe** (a saved step). Reads the clock, the stop flag and the oldest event in the store, and saves all three. Because the readings are saved, a replay takes the same branch the first run took. The procedure's own clock (`timer.fired_at`, silence windows, pacing) only moves to the saved reading.
2. **Handle.** A due timer or silence rule runs first, as in the local loop. Otherwise the oldest event runs through the matching rules. Each handler is one child context of the durable execution. A handler that calls `Human.approve` suspends the execution on a durable callback, and replay brings it back to that point. When the handler returns, its saved result is a small summary, and a replay uses the summary instead of walking the handler again.
3. **Drain the outbox** (a saved step). Messages that are due are checked against the policy at dispatch time and delivered to the sink. A denied message is archived with the denying rule ids, and a `send_denied` event goes into the inbox, exactly as in the local runtime.
4. **Wait.** If nothing is due, the execution registers a fresh callback and suspends on it.

### The idle wait

When the inbox is empty and nothing is due, the loop does this, in order:

1. It creates a durable callback with `context.create_callback`. The callback's timeout is the number of seconds until the next `On.timer` deadline, `On.silence` deadline or outbox pacing time, rounded up and at least one second. If nothing has a deadline, the callback has no timeout.
2. In one saved step it **registers the callback id in the store** (the wake record, below) and then **looks at the store again**. If an event arrived in the meantime, the step records that, the loop skips the suspension, and it goes round again.
3. Otherwise it suspends on the callback. No compute runs until the forwarder completes the callback or the timeout passes.

A callback id is used for exactly one idle wait and is never reused. The first step of the next pass clears the record. The race is closed by the order of writes on each side: the forwarder writes the event first and reads the wake record second, while the execution writes the wake record first and reads the events second. Whichever side is later sees the other's write, so an event is never stranded. If the forwarder completes a callback that the execution did not wait on (because it saw the event itself), the completion is harmless.

### Interfaces for the deployment

**Wake record.** At most one per inbox, in the store. `read_wake_callback()` returns `WakeCallbackRecord(callback_id, registered_at_epoch_seconds, wake_deadline_epoch_seconds)`. In DynamoDB it is the item `record_key = "wake#current"` with attribute `record_json`, a JSON object with those three keys. `wake_deadline_epoch_seconds` is null when the execution waits with no timeout.

**Completing the callback.** `InboxForwarder.forward(event)` does the whole job: it checks `source` against `accepted_sources`, sets `received_at` if it is missing, stores the event (a duplicate by `dedupe_by` is dropped, but still wakes the execution, because the earlier delivery may have died before waking), reads the wake record, calls `SendDurableExecutionCallbackSuccess` through the completer with the payload `{"reason": "event"}`, and deletes the record. A callback that is already completed, timed out or unknown (error codes `ResourceNotFoundException` and `CallbackTimeoutException`) is not an error. Any other error is raised so that SQS delivers the message again. `InboxForwarder.request_stop()` sets the stop flag and wakes the execution. The payload content is ignored by the execution.

**Event shape.** An event is a JSON object with a string `source` that is declared in `Inbox.sources`, plus whatever fields the rules use. The forwarder must be given the same `dedupe_by` field name as the `Inbox` declaration (the execution cannot tell it, because the forwarder runs before the execution reads anything). The dedupe key is `type:value`, the same key the local inbox uses.

**Environment variables of `reactive_lambda_handler`.**

| Variable | Meaning |
| --- | --- |
| `TACTUS_PROCEDURE_PATH` | The reactive `.tac` file packaged with the function. Relative paths resolve against `LAMBDA_TASK_ROOT`. |
| `TACTUS_REACTIVE_TABLE_NAME` | The DynamoDB table. |
| `TACTUS_REACTIVE_INBOX_ID` | The partition key value naming this inbox. Default: the file name without its extension. |
| `TACTUS_REACTIVE_OUTBOUND_QUEUE_URL` | The SQS queue for policy-approved messages. |
| `TACTUS_REACTIVE_OUTBOUND_QUEUE_FIFO` | `"true"` if that queue is FIFO. Message id becomes the deduplication id and the channel the message group. |
| `TACTUS_APPROVAL_HANDLER` | Optional, as for the one-shot entry point. |
| `TACTUS_OPERATOR_POLICY_PATH` | Optional. An operator policy (`.dw`) packaged with the function, relative to `LAMBDA_TASK_ROOT`. |
| `TACTUS_REACTIVE_POLICY_HISTORY_ACROSS_EXECUTIONS` | Optional, `"true"` by default: a new execution on the inbox counts what earlier executions did (see "Policy history across executions" below). `"false"` starts each execution's history empty. |
| `TACTUS_MODEL_KEY_SECRET_ID` | Needed when a handler calls an agent: the name of a Secrets Manager secret holding the model key, read once per cold start (see [Model key from Secrets Manager](#model-key-from-secrets-manager)). `OPENAI_API_KEY` set directly in the environment works too, but anyone who can read the function's configuration can then read the key. |

The function handler is `tactus.adapters.aws_durable.reactive_lambda_handler.handler`. The invocation event is ignored. The execution role needs `dynamodb:GetItem`, `PutItem`, `UpdateItem`, `DeleteItem` and `Query` on the table, `sqs:SendMessage` on the outbound queue, and the durable execution permissions. The forwarder role needs the same table permissions and `lambda:SendDurableExecutionCallbackSuccess`.

**DynamoDB table.** Partition key `inbox_id` (string), sort key `record_key` (string), on-demand billing, and a time-to-live on the attribute `expires_at` (dedupe markers expire after 30 days). Records, by `record_key` prefix: `event#`, `dedupe#`, `archive#`, `wake#current`, `cursor#`, `control#stop`, `policy_history#carried`, `outbound#`, `outbound_id#`, `outbound_last#`, `outbound_archive#` and `counter#`. Floating-point values are stored as text. The full list is in the module docstring of `reactive_dynamodb_store.py`. Channel names must not contain `#`.

**Outbound message.** The SQS message body is the `Outbox.send` table as JSON (`channel`, `id`, `to`, `body`, plus any extra fields). Message attributes `channel` and `message_id` are set.

**Where denials are.** A denied send is logged by the reactive function as `[POLICY] deny outbox.send ...` and `[POLICY] Outbox send denied: channel=... id=... to=... rule=...`, archived in the table as an `outbound_archive#` item with `"status": "denied"` and the `denying_rule_id`, and raised to the procedure as an `outbox` event of kind `send_denied`, which an `On.event` rule can handle.

**Starting and stopping.** Start exactly one execution per inbox id (give it a stable execution name so that a second start is refused). To stop it, call `InboxForwarder.request_stop()`, which sets the stop flag and wakes the execution. `store.request_stop()` only sets the flag: an idle execution with no timers waits on a callback with no timeout and does not see the flag until something else wakes it, so use the forwarder (build one with the store and a callback completer, as the event forwarder function does). The `tactus durable` commands do this from your machine (install `tactus[aws-durable]`; they need the table permissions and `lambda:SendDurableExecutionCallbackSuccess`):

```bash
tactus durable status --table <table> --inbox-id <inbox id> --region us-east-2
tactus durable stop --table <table> --inbox-id <inbox id> --region us-east-2
tactus durable clear-stop --table <table> --inbox-id <inbox id> --region us-east-2
tactus durable outbox --table <table> --inbox-id <inbox id> --region us-east-2 --denied
```

`status` says whether the execution is idle, how many events and outbound messages wait, and whether a stop is pending. `outbox` lists settled messages, and with `--denied` only the ones a policy denied, each with its `denying_rule_id`. The stop flag stays in the store, so call `store.clear_stop_request()` (or delete the `control#stop` item) before starting a new execution on the same inbox. The execution finishes the handler in flight, then returns a summary with `handled_event_count`, `unmatched_event_count`, `failed_handler_count`, `fired_timer_count`, `fired_silence_count`, `denied_timer_fire_count` and `stopped`.

**Policy history across executions.** A stop, `clear-stop` and a new start begin a new durable execution on the same inbox. The inbox keeps the policy history in its `policy_history#carried` item, and the new execution restores it before its policy is installed, so a rule over the history counts what earlier executions did: stopping and restarting does not reset "at most three outbound messages a day". The new execution may run under a new policy (that is what a redeploy is for); its rules decide over the carried events. Only events inside the policy's longest `within` window are kept, up to about 180 KB; when more would be needed, the oldest are dropped and a `[POLICY] Policy warning` is logged. To start each execution with an empty history instead, set `TACTUS_REACTIVE_POLICY_HISTORY_ACROSS_EXECUTIONS=false` (or pass `carry_policy_history_across_executions=False` to `create_reactive_durable_handler`).

### What is saved where

| State | Where it lives |
| --- | --- |
| Events not yet handled, the archive, dedupe memory | The store. The store is the source of truth for what remains. |
| Timer `last_fired` cursors | The store (written when the timer handler finishes) and read at the start of an execution. Within an execution the cursor is rebuilt from saved steps. |
| Outbound queue, pacing times, settled messages | The store. |
| Dogwood policy history | The execution's saved steps, by the mechanism described under [Policy across pauses](#policy-across-pauses). Every handler, timer firing and outbox drain saves the policy events it recorded, and a replay puts them back. A denial at dispatch time therefore counts sends made hours earlier, in an earlier invocation. |
| Silence countdowns | Rebuilt on every replay from the saved observations. They are not stored for a successor execution. |
| The procedure's `State` | The execution's saved steps. Each handler's saved summary carries the `State` it left, and a replay puts it back, so a handler in a later invocation sees what earlier handlers set, as it does locally. It is not stored for a successor execution, and it counts toward the size of each handler's saved result, so keep it small. |

### Design choices and trade-offs

- **A durable variant of the loop, not a patch of the local one.** The local loop blocks a thread on the inbox, keeps its progress in memory and clears the checkpoint log after each handler. None of that works under replay. `DurableReactiveEventLoop` reuses the rule matching, the scheduler, the policy gate and the outbox dispatcher, and replaces only the control flow. The core runtime gained one seam for this: `ReactiveSessionState.event_loop_factory`.
- **Dropping the handler's checkpoint log.** Locally, a finished handler's checkpoints are deleted. A durable execution cannot delete operations, so the equivalent is containment: each handler is one child context with its own operation names, and replay uses only the child's small summary. The operations stay in the AWS execution log and count toward the limits below.
- **Handlers are at-least-once.** If the function dies after a handler's work but before the handler's result is saved, the handler runs again. `Outbox.send` ids make the sends idempotent, as they do locally. The event is marked done inside the handler's context, so an event is not handled again once its summary is saved.
- **Exactly one consumer.** The store hands the oldest event that is not done to the one running execution. Two executions on one inbox id would both take it.
- **The idle wait uses a callback, not a durable wait.** A durable wait cannot be cut short by an event. A callback can be completed from outside, and its timeout covers the timers.
- **A callback the execution did not await.** If the second look at the store finds an event, the freshly created callback is abandoned. It stays open until its timeout and costs nothing.
- **Orphans in DynamoDB.** A put writes the event, then its dedupe marker, because DynamoDB has no cross-item transaction through a plain `Table`. The marker is the commit point. An event whose marker names another sequence, or that never got one within five minutes, is a leftover from a crashed put and is deleted when it reaches the head of the queue.
- **No pruning of policy history.** The local runtime prunes policy history on a background thread. Under replay that thread would race with the restore, so the durable variant leaves the history alone. It is bounded by the execution limits.
- **A failed sink delivery.** A delivery is tried three times at once. If it still fails the message stays queued, nothing is recorded as sent, and the next idle wait wakes after 30 seconds to try again.
- **`Inbox.archived` reads the live store.** A handler that reads the archive sees what the store holds when the handler runs. If the handler is replayed partway through (it paused for a person), it can see a longer archive than the first time.
- **The startup body.** A reactive procedure's optional body function runs again at the start of every invocation, using the normal replay rules for its own operations.

### Ceilings

AWS limits one durable execution to 30,000 operations and 100 MB of data written, neither of which can be raised, and to one year (see [Limits you must plan for](#limits-you-must-plan-for)). A reactive execution is meant to run for a long time, so it will reach one of them. A pass of the loop that handles one event costs two or three operations (observe, the handler's child context, and an outbox drain that is skipped when the handler queued nothing), plus the operations inside the handler. Every idle wait costs three operations (observe, callback, wake registration). Suspending at a wait or a callback is not itself limited: the quota of 1,000 pause and resume requests counts calls to the operator APIs `PauseDurableExecution` and `ResumeDurableExecution`, not waits.

What that means for the life of one execution. These figures are arithmetic from the operation counts above, not measurements:

| Load | Operations | Life of the execution |
| --- | --- | --- |
| A timer every 15 minutes with an empty handler, no events | About 6 per firing (observe, handler, observe, callback, wake registration, and an outbox drain when the handler queued something): about 576 a day | About 52 days |
| A timer every minute, no events | About 8,640 a day | About 4 days |
| Events only, handlers with no agent turn | 5 to 6 per event when the function sleeps between events | About 5,000 to 6,000 events |
| Events whose handler makes five agent turns or tool calls | 10 to 11 per event | About 2,700 to 3,000 events |

The 100 MB limit is reached separately. Each handler's saved summary carries the whole `State`, and data written adds up over the execution: a `State` of 10 KB reaches 100 MB after about 10,000 handlers and timer firings, and a `State` of 100 KB after about 1,000.

The rollover of a run into a successor execution before it reaches a ceiling is **not planned** (decided 11 December 2026). An execution that reaches a ceiling fails, and an operator starts a new one on the same inbox. The new execution reads the remaining events, the timer cursors and the carried policy history from the store; it does not get the old execution's `State` or silence countdowns. An agent that must run for months belongs on short runs, where every event is a new run and nothing accumulates: [REACTIVE_AGENTS.md](REACTIVE_AGENTS.md).

## Limits you must plan for

AWS limits durable executions, and none of these can be raised:

| Limit | Value |
| --- | --- |
| Durable operations in one execution | 30,000 |
| Total persisted data in one execution | 100 MB |
| Saved result of one step | 1 MB |
| Length of one execution | 1 year |

An earlier version of this page listed "1,000 pause and resume requests" as a limit on how often a run may wait. That was a misreading. The quota counts calls to the operator APIs `PauseDurableExecution` and `ResumeDurableExecution`, which stop and restart an execution from outside ([AWS: Pausing and resuming durable executions](https://docs.aws.amazon.com/lambda/latest/dg/durable-pause-resume.html)). A run may suspend at waits and callbacks as often as its operation count allows. A `Human.approve` costs three or more operations, a `Procedure.defer` two, and each agent turn or tool call one.

Tactus does not roll a run over into a new execution when it reaches these limits, and that is not planned. A run that goes past one fails, and the function reports which limit it reached. Design long loops so that they stay under the limits. For example, process a long list in batches and make each batch its own execution.

### Keeping a saved step under 1 MB

The saved result of a step is stored whole, so the result of an agent turn or a tool call must be small. A long conversation transcript is the usual cause of trouble, because it grows with every turn.

- Return what the next step needs, not everything the step saw. Return a summary, an identifier, or the path of a stored file, not the whole text.
- Do not pass a whole conversation or a large document through procedure state between steps. Keep it outside the run (in a bucket, say) and keep the reference.
- Cap tool results. A tool that reads a file or a web page should return an excerpt.
- Count the operations. Every agent turn, tool call, and wait is a durable operation, so an agent that loops many times in one step uses up the 30,000 quickly.

The adapter checks the size of each result before it saves it. If a result is too big, the run fails with a message that names the step and the size, rather than failing deep inside the SDK.

## Deploy, run, approve, and tear down

There are two ways to deploy: the example CDK stack, which builds everything including an approval endpoint, or a few AWS CLI commands for one function (see [Deploy without CDK](#deploy-without-cdk)).

The CDK commands below belong to the example stack in [AnthusAI/Tactus-examples](https://github.com/AnthusAI/Tactus-examples) under `deploy/aws-cdk/`, which has its own README with every option. It holds all three example stacks. You need an AWS account with credentials configured, Docker running, Node.js, and a current AWS CDK CLI (`npm install -g aws-cdk@latest`). `cdk bootstrap` creates the CDK's own stack (`CDKToolkit`), bucket, repository and roles once per account and region; skip it if the account already has them, and note that `cdk destroy` does not remove them (to remove a bootstrap you made only for this, delete the images in its ECR repository and empty its bucket first, then delete the `CDKToolkit` stack; otherwise the stack deletion fails). The stack names are fixed in `app.py` (`TactusDurableLongRunning` and others); change them there if your account has naming rules.

### Your own handler

The stack uses the ready-made entry point `tactus.adapters.aws_durable.lambda_handler.handler`. Package your `.tac` file with `tactus[aws-durable]` and set the function handler to that path. Set `TACTUS_PROCEDURE_PATH` to the file (a relative path resolves against `LAMBDA_TASK_ROOT`). The invocation event is the procedure input. To send each approval notice to your own channel, set `TACTUS_APPROVAL_HANDLER` to `package.module:callable`; the callable receives an `ApprovalNotice`. To give every run an operator policy, package a Dogwood policy file with the function and set `TACTUS_OPERATOR_POLICY_PATH` to it (resolved like `TACTUS_PROCEDURE_PATH`); a run is then checked against it and the procedure's own `Policy` block, and a path that names no file stops the function rather than running without the policy. If you need more control, call `create_durable_handler` yourself.

### Deploy without CDK

One function, no stack. Tactus with its dependencies is larger than Lambda's zip limit, so the function is a container image.

```dockerfile
FROM public.ecr.aws/lambda/python:3.13
RUN pip install "tactus[aws-durable]>=0.55.0"
COPY procedure.tac ${LAMBDA_TASK_ROOT}/
ENV TACTUS_PROCEDURE_PATH=procedure.tac
CMD ["tactus.adapters.aws_durable.lambda_handler.handler"]
```

```bash
# A role Lambda can assume, with the managed policy durable functions need
aws iam create-role --role-name my-durable-role \
  --assume-role-policy-document '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"lambda.amazonaws.com"},"Action":"sts:AssumeRole"}]}'
aws iam attach-role-policy --role-name my-durable-role \
  --policy-arn arn:aws:iam::aws:policy/service-role/AWSLambdaBasicDurableExecutionRolePolicy

# Build and push. --provenance=false matters: Docker Desktop's default pushes an image
# index with an attestation, and Lambda rejects it ("media type ... is not supported").
aws ecr create-repository --repository-name my-durable
aws ecr get-login-password | docker login --username AWS --password-stdin <account>.dkr.ecr.<region>.amazonaws.com
docker build --platform linux/arm64 --provenance=false -t <account>.dkr.ecr.<region>.amazonaws.com/my-durable:v1 .
docker push <account>.dkr.ecr.<region>.amazonaws.com/my-durable:v1

# The function, with durable execution turned on, then a version and an alias
aws lambda create-function --function-name my-durable --package-type Image \
  --code ImageUri=<account>.dkr.ecr.<region>.amazonaws.com/my-durable:v1 \
  --role arn:aws:iam::<account>:role/my-durable-role --architectures arm64 \
  --memory-size 1024 --timeout 300 \
  --durable-config RetentionPeriodInDays=7,ExecutionTimeout=172800 \
  --environment "Variables={TACTUS_MODEL_KEY_SECRET_ID=<name of a Secrets Manager secret holding your OpenAI key>}" --query FunctionArn
aws lambda publish-version --function-name my-durable
aws lambda create-alias --function-name my-durable --name live --function-version 1
```

The model key stays in Secrets Manager: the function's environment holds only the secret's name, `TACTUS_MODEL_KEY_SECRET_ID`, and the handler reads the key once per cold start (see [Model key from Secrets Manager](#model-key-from-secrets-manager)). Grant the role `secretsmanager:GetSecretValue` on that secret. `ExecutionTimeout` must be longer than the longest wait in your procedure: the example's `Human.approve` waits up to 86400 seconds (a day) and then a cooling-off period, so the 172800 seconds above (two days) leaves room.

To use an operator policy, add `COPY operator.dw ${LAMBDA_TASK_ROOT}/` and `ENV TACTUS_OPERATOR_POLICY_PATH=operator.dw` to the Dockerfile.

**What a paused run looks like.** `aws lambda get-durable-execution` reports a run that waits for a person as `RUNNING`. The history (`get-durable-execution-history`) shows why: the last events are a `CallbackStarted` for the approval and an `InvocationCompleted`, and no invocation is running, so nothing is billed until the callback arrives.

**Approving without the CDK stack.** There is no endpoint. Find the request in the function's log: `aws logs tail /aws/lambda/my-durable --since 10m | grep "Durable approval requested"` shows a line with `callback_id=...`. Then complete the callback with the AWS CLI: `aws lambda send-durable-execution-callback-success --callback-id "<callback_id>" --result '{"approved": true}' --cli-binary-format raw-in-base64-out`. Send `{"approved": false}` to reject.

**Where policy decisions are.** Every denial is a `[POLICY] deny <action> requested by ...` line, with the deciding rules, in the function's log group. The full policy history is in the execution's saved steps: each step's result carries a `__tactus_policy_delta__` with the events it recorded, allowed and denied (see them with `aws lambda get-durable-execution-history --include-execution-data`). A step whose action was denied is saved as a succeeded step with a `policy_denial` entry, not as a failed step, so that a replay restores the denied request into the history (rules that count denials keep counting it) and raises the same denial again.

To change the procedure, push a new tag, run `aws lambda update-function-code --function-name my-durable --image-uri ...:v2`, publish a version, and `aws lambda update-alias --name live --function-version 2`. To tear down, delete the function (deletion finishes in the background, about 30 seconds), its log group `/aws/lambda/my-durable`, the repository, the secret if you made one for this, and the role (detach `AWSLambdaBasicDurableExecutionRolePolicy` from it first with `aws iam detach-role-policy`, then `aws iam delete-role`).

### Deploy

```bash
git clone https://github.com/AnthusAI/Tactus-examples
cd Tactus-examples/deploy/aws-cdk
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cdk bootstrap
cdk deploy -c openai_secret_id=<name of a Secrets Manager secret holding your OpenAI key>
```

The CDK command-line tool must be at least as new as the `aws-cdk-lib` package from `requirements.txt`, or `cdk` stops with a "Cloud assembly schema version mismatch" error. Upgrade it with `npm install -g aws-cdk@latest`.

The stack packages the procedure with `tactus[aws-durable]` as a container image (Tactus is larger than the zip size limit), creates the durable Lambda function with an alias named `live`, and creates the approval endpoint. It prints these stack outputs: `FunctionName`, `FunctionQualifier`, `ApprovalEndpointUrl`, and `ApprovalTokenSecretArn`.

### Start an execution

```bash
aws lambda invoke \
  --function-name "<FunctionName>:live" \
  --invocation-type Event \
  --cli-binary-format raw-in-base64-out \
  --payload '{"topic": "the 2.0 release"}' \
  response.json
```

Durable functions are invoked by a version or alias, not by the bare name (listing executions is the reverse: it takes the bare function name and rejects an alias). The payload is the procedure's input. Use `--invocation-type Event`: Lambda refuses a synchronous invocation of a durable function whose execution timeout is over 30 minutes, and an asynchronous one returns an empty response. Add `--durable-execution-name <name>` to give the execution a name you choose. The execution runs the drafting turn, then pauses at the approval and stops costing compute. List the executions to find it and its state, then read its result once it has finished:

```bash
aws lambda list-durable-executions-by-function --function-name "<FunctionName>"
aws lambda get-durable-execution --durable-execution-arn "<DurableExecutionArn>" \
  --query '{status: Status, result: Result, error: Error}'
aws lambda get-durable-execution-history --durable-execution-arn "<DurableExecutionArn>"
```

The history lists each saved step (agent turns, model calls, `Step.checkpoint`, direct tool calls) and each wait, so you can see that a replay did not repeat them.

### Approve

The approval request, with its `callback_id`, is written to the function's log as a `Durable approval requested` line. Approve it through the endpoint, using the bearer token stored in the secret named by `ApprovalTokenSecretArn`:

```bash
curl -X POST "<ApprovalEndpointUrl without its trailing slash>/callbacks/<callback_id>" \
  -H "authorization: Bearer <token>" \
  -H "content-type: application/json" \
  -d '{"approved": true}'
```

Or complete the callback yourself with the AWS SDK, for example `boto3.client("lambda").send_durable_execution_callback_success(CallbackId="<callback_id>", Result=b'{"approved": true}')`.

The function resumes, waits out the cooling-off time without compute, and finishes. To reject, send `{"approved": false}`. Doing nothing for 24 hours has the same effect, because of the example's `timeout` and `default`.

### Tear down

```bash
cdk destroy
```

This removes the functions, the endpoint, the token secret, and their logs. It does not remove anything your procedure created outside the stack.

## Redeploying while executions are paused

A paused durable execution is pinned to the function version that started it, so it resumes on the old code and the old policy, with no error. In testing, a refund of 900 went through on a resumed run that the new cap denies. Before you tighten a policy, list what is in flight and stop what should not resume: `tactus durable runs` and `tactus durable stop-runs --older-than-alias` (see [Policy across pauses](#policy-across-pauses) for the options). A redeploy while an execution is paused also delays CloudFormation's cleanup of the old function version, so a later `cdk destroy` can fail with "Exceeded attempts to wait"; stop the runs first.

## Model key from Secrets Manager

Set `TACTUS_MODEL_KEY_SECRET_ID` to the name of a secret whose plain-text value is the OpenAI key. The handler reads it once per cold start into `OPENAI_API_KEY`, so the key is not in the function configuration. Grant the function role `secretsmanager:GetSecretValue` on that secret.

A `Decision` with `provider = "typesafe"` needs a Typesafe key instead. Set `TACTUS_TYPESAFE_KEY_SECRET_ID` to the name of a secret holding it; the handler reads it the same way into `TYPESAFE_API_KEY`. A decision with `provider = "openai"` uses the OpenAI key above.

## Installing

Tactus does not depend on AWS. The durable execution SDK is an optional extra:

```bash
pip install "tactus[aws-durable]>=0.55.0"
```

The adapter ships from Tactus 0.55.0 on.

Without the extra, no module in Tactus imports anything from AWS. Local replay tests for the adapter run in CI against the SDK's testing package, without an AWS account or credentials.

## See also

- [Durability](DURABILITY.md): checkpoint and replay, `Procedure.defer`, `Procedure.await_children`
- [Policy](POLICY.md#pausing-and-resuming): policy history across a pause
- [BDD testing](BDD_TESTING.md): writing and running specifications in mock mode
