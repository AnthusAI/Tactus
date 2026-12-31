# Reactive procedures

> **Most reactive agents do not need this page.** A reactive agent can be built from short runs, one ordinary run per event, which share a saved session. That needs no process that stays up, works on every host and is the recommended design: see [Reactive agents from short runs](REACTIVE_AGENTS.md). This page describes the other option, a **reactive procedure**: one process that stays up and runs `On.event`, `On.timer` and `On.silence` rules. Choose it when you run and watch the process yourself, or when you want rules that can be inspected, dry-run and tested without a model. [Choosing a host and a durability model](CHOOSING_A_HOST.md) compares the options.

> **Status: implemented (B1 to B7).** This page describes the reactive-procedure surface of epic `tcts-b5d473`. In: `Procedure { mode = "reactive" }`, `Inbox`, `On.event` with inspectable matchers or a plain-function `when`, `On.timer`, `On.silence`, `Outbox` with pacing and dispatch-time Dogwood checks (`event.receive`, `timer.fire`, `outbox.send`), history pruning, `tactus.start`, `tactus run --reactive` (`--name`, `--events -`), `tactus send`, and `tactus inbox show` / `tactus inbox test`. A runnable embedding example (B6) is in `examples/embedding/`. Running the same file as an AWS Lambda durable function (B7) is described under [On AWS Lambda](#on-aws-lambda).

A normal procedure runs once, returns, and exits. A **reactive procedure** stays running. It waits for events (an email arrives, a webhook fires, a clock reaches 08:00), decides which of its rules the event matches, runs that rule's handler, and goes back to waiting. Replies leave through an outbox that paces them and asks the policy before each send. This suits an agent that works a support inbox for months.

## Try it in two minutes

You need Python 3.10 to 3.13. The example file is in the Tactus repository, not in the installed package, so clone it next to your install:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install tactus
git clone https://github.com/AnthusAI/Tactus
cd Tactus
tactus test examples/86-reactive-refund-desk.tac --mock
echo '{"source": "email", "id": "m-1", "subject": "Refund please", "from": "ada@example.org"}' \
  | tactus run examples/86-reactive-refund-desk.tac --reactive --events -
```

The first command runs the specifications with no model and no network. The second prints one JSON line, the reply the refund rule queued. The example uses no model, so it needs no API key. Diagnostic logs go to standard error, so standard output carries only outbound messages and can be piped.

## The example in one file

The file below is the whole procedure: a refund desk that answers refund emails, escalates urgent senders, archives everything else, sends a digest of the archive every morning and raises an alarm if the mail feed goes quiet. The full file, with its specifications, is [`examples/86-reactive-refund-desk.tac`](../examples/86-reactive-refund-desk.tac).

```lua
Inbox {
    sources = {"email", "heartbeat"},
    dedupe_by = "id",
    when_nothing_matches = "archive",
    conflict = "all"
}

Outbox {
    channels = { email = {pace = "1m"} }
}

On.event "urgent_escalation" {
    source = "email",
    when = all_of(
        contains_any_ignoring_case("subject", {"chargeback", "lawyer", "urgent"}),
        never(ends_with_ignoring_case("from", "@example.com"))
    ),
    handle = function(event)
        Outbox.send {
            channel = "email",
            id = "escalation-" .. event.id,
            to = "duty-manager@example.com",
            body = "Urgent message from " .. event.from .. ": " .. event.subject
        }
        return Stop
    end
}

On.event "refund_request" {
    source = "email",
    when = any_of(
        contains_any_ignoring_case("subject", {"refund", "money back"}),
        starts_with_ignoring_case("subject", "re: refund")
    ),
    handle = function(event)
        Outbox.send {
            channel = "email",
            id = "refund-reply-" .. event.id,
            to = event.from,
            body = "Thanks for writing. We have started your refund and will confirm shortly."
        }
    end
}

On.timer "morning_digest" {
    every = "1d", at = "08:00", timezone = "America/Los_Angeles",
    handle = function(timer)
        local overnight_archived_events = Inbox.archived({since = timer.last_fired})
        Outbox.send {
            channel = "email",
            id = "digest-" .. timer.scheduled_for,
            to = "support-lead@example.com",
            body = "Unmatched messages since the last digest: " .. #overnight_archived_events
        }
    end
}

On.silence "mail_feed_went_quiet" {
    source = "heartbeat",
    after = "15m",
    handle = function(silence)
        Outbox.send {
            channel = "email",
            id = "silence-" .. silence.scheduled_for,
            to = "ops@example.com",
            body = "No heartbeat for " .. silence.quiet_for
        }
    end
}

Procedure { mode = "reactive" }
```

The example also carries a `Policy([[...]])` block, shown under [Policy](#policy), and two specifications.

Reading it from the top:

- **`Inbox`** says which sources the procedure listens to, how duplicates are recognised, and what happens to an event no rule wants.
- **`Outbox`** declares the channels replies may leave through, and how fast each channel sends.
- **`On.event`** rules are checked in the order they are written. `urgent_escalation` is first and returns `Stop`, so an urgent refund request is escalated and does not also get the standard reply.
- **`On.timer`** fires on the procedure's clock. `timer.last_fired` lets the digest ask for exactly the events archived since the previous digest.
- **`On.silence`** fires when something expected does not happen: here, no `heartbeat` event for 15 minutes.
- **`Procedure { mode = "reactive" }`** has no body function. A reactive procedure's behaviour is its rules, so you do not write a dummy `function(input) end`.

## The reactive lifecycle

```
Start -> Receive -> Match/Handle -> Archive -> Timers -> Outbox dispatch -> Stop
```

1. **Start.** The procedure loads, validates (including its rules and policy) and begins waiting.
2. **Receive.** An event arrives through one of the [front doors](#front-doors). If its source is not in `Inbox.sources`, or its `dedupe_by` field was already seen, it is dropped. Otherwise it is recorded in the policy history as `event.receive` (with its `source` and `kind`) before any handler can act on it.
3. **Match and handle.** Rules are evaluated in declaration order. Each matching rule's handler runs. A handler that returns `Stop` ends handling of this event: no later rule runs.
4. **Archive.** An event that no rule matched is archived when `when_nothing_matches = "archive"`. It stays readable through `Inbox.archived`.
5. **Timers.** Timer and silence rules fire on the procedure's clock, between events, using the same handler machinery.
6. **Outbox dispatch.** Messages queued by `Outbox.send` leave in the background at each channel's pace. Policy is asked again at dispatch time.
7. **Stop.** On `stop`, the handler in flight finishes, nothing new starts, queued messages stay queued, and the procedure exits.

**Handling is serial.** Events are handled one at a time in arrival order. A second event waits until the first event's rules have all finished. Handlers need no locking.

**Handlers may pause.** A handler can call `Human.approve` or anything else that suspends a procedure. Core suspend and resume applies: the handler's checkpoints are kept while it waits, and cleared once it completes, so memory stays flat after tens of thousands of events. In Python, a paused handle reports `running.paused_status` (for example `"WAITING_FOR_HUMAN"`), keeps the event in flight, and `running.resume()` continues from the saved checkpoints.

**A failing handler does not stop the procedure.** If a handler raises, the failure is logged and counted, the event is finished, and the next event runs. A failed handler is not resumed, so its checkpoints are cleared along with its other per-handler state.

**Nothing accumulates between events.** After each event Tactus clears the per-handler checkpoint log, the tool call history (`Tool.called`, `Tool.last_call` and the per-tool counts see only the current handler), the policy decisions recorded against tool calls, agent conversation history, and the cost events held by the log handler (their totals are kept). State you write with `State.set` or `State.append` is yours and is never cleared, so do not append to it forever. To keep agent conversation history across events, start with `retain_message_history_across_handlers=True`.

## Declaring the inbox

```lua
Inbox {
    sources = {"email", "heartbeat"},
    dedupe_by = "id",
    when_nothing_matches = "archive",
    conflict = "all"
}
```

| Field | Type | Default | Meaning |
| --- | --- | --- | --- |
| `sources` | list of strings | required | The event sources this procedure accepts. An event from any other source is rejected at the front door. |
| `dedupe_by` | string | none | The event field whose value identifies an event. A second event with the same value is dropped, whichever front door delivered it. Without it, nothing is deduplicated. |
| `when_nothing_matches` | `"archive"` or `"drop"` | `"archive"` | `"archive"` keeps unmatched events, readable through `Inbox.archived`. `"drop"` forgets them. |
| `conflict` | `"all"` or `"first"` | `"all"` | `"all"` runs every matching rule in declaration order until a handler returns `Stop`. `"first"` runs only the first matching rule, as if every handler returned `Stop`. |

A reactive procedure has exactly one `Inbox`. Deduplication remembers the most recent 10000 values of the `dedupe_by` field; an event without that field is never treated as a duplicate.

### Events

An event is a table. These fields are reserved; everything else is yours:

| Field | Meaning |
| --- | --- |
| `source` | Which declared source produced it. Required. |
| `id` | The identity used by `dedupe_by`. |
| `kind` | An optional sub-type, recorded in policy history. |
| `received_at` | Set by Tactus when the event arrives (an ISO 8601 timestamp). |
| `archived_at` | Set by Tactus on an archived event when it is archived (an ISO 8601 timestamp). |

### Reading the archive

`Inbox.archived(filter)` returns the archived events, oldest first. The filter table is optional.

| Filter field | Meaning |
| --- | --- |
| `since` | Only events archived after this timestamp, such as `timer.last_fired`. |
| `source` | Only events from this source. |

## Event rules

```lua
On.event "refund_request" {
    source = "email",
    when = contains_any_ignoring_case("subject", {"refund"}),
    handle = function(event)
        ...
    end
}
```

| Field | Type | Meaning |
| --- | --- | --- |
| name (the string before the table) | string | Unique rule name. Appears in logs, `tactus inbox show` and specifications. |
| `source` | string | The rule only sees events from this source. Must be in `Inbox.sources`. |
| `when` | matcher or function | The condition. Omit it to match every event from `source`. |
| `handle` | function(event) | Runs when the rule matches. Return `Stop` to end handling of this event. |

### Matchers

Matchers are built from helper functions. Because they are data and not code, Tactus can print them, explain which leaf was true, and run them against a sample event without running a handler. Each leaf takes the event field first, either as a name (`"subject"`, or `"payload.email"` for a nested field) or as a field reference (`event.subject`, `event.payload.email`). The two forms are equivalent. `event` here is the load-time field reference; inside `function(event)` the parameter shadows it.

| Matcher | True when |
| --- | --- |
| `equals(field, value)` | the field is exactly `value` |
| `equals_ignoring_case(field, value)` | the field equals `value`, ignoring upper and lower case |
| `starts_with_ignoring_case(field, prefix)` | the field starts with `prefix`, ignoring case |
| `ends_with_ignoring_case(field, suffix)` | the field ends with `suffix`, ignoring case |
| `contains_any_ignoring_case(field, {words})` | the field contains at least one of the words, ignoring case |
| `contains_all_ignoring_case(field, {words})` | the field contains every one of the words, ignoring case |

Combinators join them:

| Combinator | True when |
| --- | --- |
| `all_of(matcher, ...)` | every matcher is true |
| `any_of(matcher, ...)` | at least one matcher is true |
| `never(matcher)` | the matcher is false |

A missing field makes a leaf false. `never` of a leaf on a missing field is therefore true. A field that is not text makes the text leaves (everything except `equals`) false. A matcher can be serialized to plain data with `matcher.to_dict()`, which is also what `tactus inbox show --json` prints, so a host can pre-filter events.

`tactus validate` also warns about a rule that can never match (for example `all_of(equals("kind", "a"), equals("kind", "b"))` or `any_of()`) and about two rules on one source with the same condition.

### Raw Lua comparisons fail at load time

Do not write `when = event.kind == "refund"`, or pass a Lua comparison into `all_of`. Lua evaluates `==` immediately, to a plain boolean, before Tactus can see the condition. Tactus detects this and refuses to load the file:

```
On.event "refund_request": a Lua boolean was passed where a matcher is expected.
Lua == is evaluated eagerly. Use equals / equals_ignoring_case, or when = function(event).
```

### The escape hatch: `when = function(event)`

For a condition the helpers cannot express, `when` may be a plain function that returns a boolean:

```lua
when = function(event)
    return #event.body > 5000 and event.attachments ~= nil
end
```

Caveats:

- `tactus inbox show` marks the rule as an uninspectable custom function, and `tactus inbox test` can only report true or false for it, not which part was true.
- It must be pure. Calling a tool, an agent, `Human.approve`, `File.read`, `Outbox.send` or anything else with a side effect is blocked.
- It runs on a small budget of 200,000 Lua instructions and a quarter of a second of wall-clock time. A runaway loop is cut off.
- It sees only event data and pure helpers (`string`, `table`, `math`, `utf8` and the basic type functions). Any other global, such as `Tool`, `File` or `Outbox`, raises an error. Local values captured above the rule, such as a tool assigned to a `local`, are refused when called: a tool, agent, `Human`, `File`, procedure call or `Outbox.send` inside a condition fails while it is being evaluated.
- If the function errors, is blocked or exceeds its budget, the failure is logged, the rule is treated as not matching, and the remaining rules continue normally.

Prefer matchers. Keep the escape hatch for the rare rule that needs it.

## Timer rules

```lua
On.timer "morning_digest" {
    every = "1d",
    at = "08:00",
    timezone = "America/Los_Angeles",
    handle = function(timer)
        ...
    end
}
```

| Field | Type | Meaning |
| --- | --- | --- |
| `every` | duration string | How often the timer fires: `"30s"`, `"15m"`, `"6h"`, `"1d"`. |
| `at` | `"HH:MM"` | With `every = "1d"`, the local time of day to fire. Not allowed with shorter periods. |
| `timezone` | IANA zone name | The zone `at` is read in. Defaults to UTC. Daylight-saving changes are followed. |
| `handle` | function(timer) | Runs each time the timer fires. |

Rules of the schedule:

- `every` alone is an interval timer: the first firing is one interval after the procedure starts.
- `at` with `every` as a whole number of days (`"1d"`, `"2d"`) is anchored to the wall clock in `timezone`. The slot is the local date plus `at`, so it stays at 08:00 local time through daylight-saving changes. A local time that does not exist on a spring-forward day fires at the first valid instant after the gap, and an ambiguous time on a fall-back day fires once. `at` without `every` means `"1d"`.
- A slot that was missed (a long handler, or the procedure being stopped) fires once, late, and the following slot is the next one after that moment. Missed firings are never replayed in a burst.
- `tactus validate` rejects an unparseable duration, an `at` that is not 24-hour `HH:MM`, a `timezone` that is not an IANA name, an `at` with a period shorter than a day, a `timezone` without `at`, unknown fields, and duplicate timer names.

The `timer` argument has these fields. Times are ISO-8601 text, so they can be concatenated into ids and passed straight to `Inbox.archived({since = ...})`.

| Field | Meaning |
| --- | --- |
| `name` | The rule's name. |
| `scheduled_for` | The slot that was due, in the timer's own zone, such as `2026-05-05T08:00:00-07:00`. |
| `fired_at` | When the handler started, in UTC. |
| `last_fired` | `fired_at` of the previous firing, or the procedure's start time on the first firing. |

`last_fired` is saved when the handler finishes. With disk storage (`tactus run --reactive --name`, or a `FileStorage` run) it lives in `timer_cursors.json` beside the run's inbox, so a restart neither fires a timer that already fired nor loses the digest cursor. A restart after a handler was interrupted fires that slot again, the same at-least-once rule as events. With memory storage the cursor lasts as long as the process.

Timer handlers run in the same serial loop as event handlers: a due timer runs between events, never concurrently with one, and a handler that pauses (for example on `Human.approve`) holds the loop exactly as an event handler does. A timer that throws is logged and counted in `failed_handler_count`, and it fires again at its next slot.

Timers run on the procedure's clock, so a test advances time without waiting. In Python, `RunningReactiveProcedure(..., procedure_clock=clock, reactive_inbox=SimulatedTimeInbox(...))` drives a procedure through a simulated day in microseconds; see `tactus/reactive/simulated_time_inbox.py`.

Before every timer or silence handler runs, the loop calls one hook, `authorize_timer_fire(record)`, with `kind` (`"timer"` or `"silence"`), `rule_name` and the payload fields. It returns whether the handler may run. The default allows everything; B5 connects it to the policy as the `timer.fire` action. A denied firing skips the handler, is counted in `denied_timer_fire_count`, and the schedule still advances.

## Silence rules

```lua
On.silence "mail_feed_went_quiet" {
    source = "heartbeat",
    after = "15m",
    when = function(event) return event.kind == "ping" end,
    handle = function(silence)
        ...
    end
}
```

| Field | Type | Meaning |
| --- | --- | --- |
| `source` | string | The source to watch. It must be in `Inbox.sources`. |
| `after` | duration string | How long without a matching event counts as silence. |
| `when` | function (or matcher, once matchers land) | Optional. Only events matching this reset the countdown. Same rules as `On.event`; a failing `when` counts as not matching. |
| `handle` | function(silence) | Runs once when the window passes with no matching event. |

The countdown starts when the procedure starts, and each matching event restarts it from the moment the loop receives that event. Events arriving more often than `after` mean the handler never fires. After firing, the rule stays quiet until a matching event arrives and the countdown starts again. Silence state is not persisted: after a restart the countdown begins again from the new start.

The `silence` argument has `name`, `source`, `scheduled_for` (when the window ended, UTC), `fired_at`, `quiet_for` (compact text such as `"15m"`), `quiet_for_seconds`, and `last_seen` (the last matching arrival, absent if there was none).

## Outbox

```lua
Outbox {
    channels = {
        email = {pace = "1m"}
    }
}

Outbox.send {
    channel = "email",
    id = "refund-reply-m-1041",
    to = "ada@example.org",
    body = "Your refund has started."
}
```

`Outbox` declares channels. Each channel has a `pace`, the minimum time between two sends on it. Omit `pace` for no spacing.

`Outbox.send` queues a message and returns at once; it does not send. The message leaves later, in the background.

| Field | Required | Meaning |
| --- | --- | --- |
| `channel` | yes | A channel declared in `Outbox`. |
| `id` | yes | A stable identity. A message whose `id` was already queued is dropped, so a handler that runs twice does not send twice. |
| `to` | yes | The recipient, in whatever form the channel's consumer expects. |
| `body` | yes | The message content. |

Any extra fields (such as `subject`) travel with the message to the consumer.

Sending to a channel that `Outbox` did not declare, or leaving out a required field, raises an error in the handler, which counts as a failed handler. The first message on a channel leaves at once; each later one waits until `pace` has passed since the previous dispatch on that channel. Messages are never reordered within a channel, a denied message does not start the pacing interval, and channels are paced independently. The last dispatch time, the queue and the ids already seen are kept with the run, so pacing and idempotence continue after a restart of a file-backed run.

Dispatched messages go to the run's local sinks: any callbacks registered with `running.on_outbound`, the terminal (`tactus run --reactive` prints one JSON line per message to standard output), and an optional file (`--outbound-file PATH` appends one JSON line per message). With no sink registered, messages are written to the log.

At dispatch time the message is checked against policy as the action `outbox.send`; both the author and the operator layer must allow it. If it is denied, it is not sent and it is archived with the ids of the denying rules and the layer explanation (`denying_rule_id`, `denial_reason`). A new event enters the inbox with `source = "outbox"`, `kind = "send_denied"`, `message_id`, `channel`, `to`, `denying_rule_id` and `reason`, so a rule can react. A rule may listen to `source = "outbox"` without listing `outbox` in `Inbox.sources`; the source is internal and front doors cannot send it. Outbox messages are delivered to whatever consumes them: a callback (`on_outbound`), the terminal, or a queue. The runtime never sends mail itself.

Direct tool calls still work as before. A handler may call `send_email{...}` as a tool, and that call is governed by its own `send_email` policy action, immediately, with no pacing or queue. Use `Outbox.send` when you want pacing, deduplication and dispatch-time policy.

## Reactive mode declaration

<!-- listing: skip because it shows the mode declaration alone; the inbox is shown on the pages that follow -->
```lua
Procedure {
    mode = "reactive"
}
```

A reactive procedure has no `input`, and its body function is optional: leave it out, or supply a function that runs once at startup before any event is handled. `tactus validate` accepts the file, and `tactus run --reactive` (or `tactus.start`) starts it. A file with `Inbox` and `On.*` rules but no `mode = "reactive"` fails validation with a message that says so.

## Front doors

Three ways to deliver events to a running procedure. They share one inbox, so `dedupe_by` applies across all of them.

### From Python

```python
import tactus

running = tactus.start("support.tac")
running.on_outbound(lambda message: print(message["to"], message["body"]))
running.send({"source": "email", "id": "m-1041", "subject": "Refund please", "from": "ada@example.org"})
running.stop()
```

| Call | Meaning |
| --- | --- |
| `tactus.start(path)` | Loads and starts the procedure in the background and returns a handle. |
| `running.send(event)` | Delivers one event (a dict). Returns once the event is accepted, not once it is handled. |
| `running.on_outbound(callback)` | Calls `callback(message)` for every message the outbox dispatches. |
| `tactus.start(path, on_outbound=callback)` | The same, registered before the procedure starts. Use it with a named, file-backed run, so messages left queued by an earlier run are delivered to your callback and not only logged. |
| `running.stop()` | Stops the procedure; waits for the handler in flight, then returns the final execution result. |
| `running.resume()` | Continues a procedure that paused inside a handler. |
| `running.archived_events()` | The events no rule matched (the most recent 1000). |
| `tactus.start(path, run_name=NAME, storage_backend=FileStorage())` | A named run whose inbox, outbox, pacing clock and `State` are kept in file storage and survive a restart. Without a file storage backend, everything lives in memory. |

### Named local socket

```bash
tactus run support.tac --reactive --name support-desk
tactus send support-desk '{"source": "email", "id": "m-1041", "subject": "Refund please", "from": "ada@example.org"}'
```

`--name` makes the running procedure listen on a Unix domain socket named `NAME.sock` in `~/.tactus/run/` (set `TACTUS_RUN_DIR` to use another directory). The directory is made private to you (mode 0700) and the socket is mode 0600. A socket left behind by a crashed run is detected (nothing answers on it) and replaced; a socket with a live listener is refused, and a regular file at that path is never deleted. The socket is removed when the run stops. `tactus send <name> <json>` delivers one event to it and prints `{"accepted": true}`, or `{"accepted": false, ...}` for a duplicate; it exits with status 1 if the event is invalid, rejected, or nothing is listening. Press Ctrl-C in the first terminal to stop it.

A named run uses file storage (`~/.tactus/storage/`, or `--storage-path`), so its `State`, its not-yet-handled events, the archive, the deduplication memory and its outbox are still there when you start the same name again. An event that was in flight when the process died is handled again on restart, which is why `Outbox.send` ids matter. Disk use stays bounded: the archive keeps the most recent 1000 events, the deduplication memory the most recent 10000 values, and the journals compact themselves. Reactive runs execute in-process; the Docker sandbox is not used.

### Piped JSONL

```bash
cat events.jsonl | tactus run support.tac --reactive --events -
```

`--events -` reads one JSON event per line from standard input. Blank lines are skipped and a line that is not a JSON object is reported on standard error and skipped. When input ends, the procedure finishes every event it has accepted and stops; Ctrl-C stops after the handler in flight. A summary of accepted, duplicate and rejected lines goes to standard error. Messages that are not yet due under their channel's pace when input ends are left queued (they are sent on the next start of a named, file-backed run).

### Embedding in a host service

[`examples/embedding/refund_desk_webhook_service.py`](../examples/embedding/refund_desk_webhook_service.py) is a small webhook server that starts the refund desk with `tactus.start`, pre-filters posted events with the serialized matchers (`matcher_from_dict`), forwards them with `running.send`, prints dispatched messages through `running.on_outbound`, and calls `running.stop()` on SIGINT or SIGTERM. Its [README](../examples/embedding/README.md) has the commands.

### On AWS Lambda

> **A demonstration, not the supported way to run a reactive agent on AWS.** The supported way is short runs on Amazon Bedrock AgentCore: one run per event, sharing a session ([REACTIVE_AGENTS.md](REACTIVE_AGENTS.md), [CHOOSING_A_HOST.md](CHOOSING_A_HOST.md)). What follows shows that the same file can run inside one durable execution, which has a limited life.

The same file runs as an AWS Lambda durable function with no change. Events arrive through a forwarder Lambda that writes them to a DynamoDB inbox and wakes the suspended function, and the function costs nothing while it waits. A few things differ from a local run:

- Events, the archive, timer cursors and the outbox queue live in the external store, not in `~/.tactus`.
- `Inbox` deduplication is done by the store. Its memory is bounded by a time-to-live (30 days by default) instead of a count of 10000 values.
- Handlers are replayed from saved steps, so the rules in [Durability](DURABILITY.md) apply to handler code: put anything non-deterministic inside a checkpointed step.
- A handler that pauses for a person pauses the whole function, as locally, and events that arrive meanwhile wait in the store.
- The `Outbox` pacing clock and the `On.silence` countdowns follow clock readings saved in the execution, so they behave the same on replay.
- AWS limits one execution to 30,000 operations, 100 MB of data written and one year. Every procedure reaches one of them: by arithmetic from the operation counts, a timer every 15 minutes ends an execution in about 52 days and a timer every minute in about 4 days. The execution then fails and an operator starts a new one, which does not get the old one's `State`. Rolling over into a successor execution is not planned. (The quota of 1,000 pause and resume requests, cited here before, counts operator API calls and does not limit waits.)

[DURABLE_LAMBDA.md](DURABLE_LAMBDA.md#reactive-procedures-on-lambda) has the architecture, the store layout, the environment variables and the design trade-offs.

## Inspecting and dry-running rules

```bash
tactus inbox show support.tac
tactus inbox test support.tac --event event.json
tactus inbox test support.tac --event event.json --dry-run
```

`tactus inbox show` prints each rule with its conditions as a tree. For the example:

```
On.event "urgent_escalation" (source: email)
  all of:
    - subject contains any of "chargeback", "lawyer", "urgent" (ignoring case)
    - never:
        - from ends with "@example.com" (ignoring case)
On.event "refund_request" (source: email)
  any of:
    - subject contains any of "refund", "money back" (ignoring case)
    - subject starts with "re: refund" (ignoring case)
```

A rule whose `when` is a plain function is marked `custom function (uninspectable)`. `tactus inbox show` and `tactus inbox test` cover `On.event` rules only. `On.timer` and `On.silence` rules are not listed. `--json` prints the rules as data.

`tactus inbox test` evaluates one sample event, a JSON file, against every rule and reports which rules matched and which leaf conditions were true. It never runs a handler. `--dry-run` is accepted to make the intent explicit. Each rule prints its verdict and its leaves with what was observed, for example `subject contains any of "refund" (ignoring case): true (found "refund")`; `--json` prints the same as data.

In a `Specifications` block, the same check is available as steps: `Then the rule "refund_request" should match the sample event {"source": "email", "subject": "Refund please"}`, `Then the rule "refund_request" should not match the sample event {...}` (or `should miss`), and `Then the rule "refund_request" should explain that "subject starts with \"re: refund\" (ignoring case)" is false for the sample event {...}`. They load the procedure's rules and never run a handler.

## Policy

Reactive procedures are governed by [Dogwood policy](POLICY.md) like any other. Three new actions are recorded and decided:

| Action | When it is decided or recorded | Input fields |
| --- | --- | --- |
| `event.receive` | When an event is accepted, before any handler runs. | `source`, `kind` |
| `timer.fire` | When a timer or silence rule fires, before its handler runs. A denial skips the handler. | `name`, `kind` (`"timer"` or `"silence"`) |
| `outbox.send` | When the outbox is about to dispatch a message, not when a handler queues it. | `channel`, `id`, `to`, `subject`, `body_length` |

`event.receive` is recorded and never refused. The other two are decided, and their `response` is recorded when the timer handler is about to run or after the message is delivered, so rules can count what really happened.

The example's policy limits the outbox to three sends a day and blocks sends shortly after an untrusted event:

```
@id("baseline")
permit (principal, action, resource);

@id("three_outbound_messages_per_day")
forbid (principal, action == Tactus::Action::"outbox.send", resource)
when temporal {
    3 <= count for (t: Timepoint). where (
        formerly within 24h (Tactus::Action::"outbox.send"::response{ input.channel: _ } && tp(t))
    )
};

@id("no_outbound_right_after_untrusted_event")
forbid (principal, action == Tactus::Action::"outbox.send", resource)
when temporal {
    formerly within 5m Tactus::Action::"event.receive"::response{ input.source: "untrusted_webhook" }
};
```

Because the outbox is paced, four queued messages dispatch one minute apart: the first three pass, and the fourth is denied by `three_outbound_messages_per_day` at dispatch time, archived with that rule id, and reported back as an `outbox` event.

### History stays bounded

A procedure that runs for months would accumulate unlimited policy history. In reactive mode Tactus prunes events older than the longest `within` window in the author and operator policies, plus a safety margin, and rebuilds the authorizer from what is left. Verdicts are identical to those from the full history. Pruning runs every five minutes, rebuilds each layer's history under its lock, and compacts the stored policy events (the run's `policy-events.jsonl` file, or the in-memory list). A rule with no readable `within` window cannot be pruned: Tactus warns when the procedure loads and keeps the full history. See [Bounded history for always-on procedures](POLICY.md#bounded-history-for-always-on-procedures).

## Stopping and restarting

- **Python:** `running.stop()`. **Named socket or terminal:** Ctrl-C. **Pipe:** end of input.
- The handler in flight always finishes. Events not yet started are not lost from the front door's point of view but are not handled by this run.
- Messages still in the outbox when the procedure stops stay queued and are not dispatched. In a file-backed run they are dispatched, still paced, after the next start.

## Testing

Use `Specifications` with `tactus test --mock` for deterministic checks. The two scenarios in the example use the rule-matching steps to prove a refund email matches `refund_request` and not `urgent_escalation`, and that an unrelated email matches no rule and so would be archived. Test timers and silence rules by advancing the procedure clock rather than waiting.

## What lands when

This page describes the shipped surface for B1 to B7 of epic `tcts-b5d473`. If this page and the shipped behaviour differ, fix the page in the same change.
