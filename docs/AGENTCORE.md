# Running a Procedure on Amazon Bedrock AgentCore

A Tactus procedure can run on [Amazon Bedrock AgentCore Runtime](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agents-tools-runtime.html) without any change to the `.tac` file. Each AgentCore runtime session is one run of the procedure. The run's saved steps and policy history are kept in [AgentCore Memory](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/memory.html), so a run that waits for a person, a timer or other runs can stop, release its compute, and continue later.

This page is written for procedure authors and operators. The adapter is optional: base Tactus never imports it, and everything it adds is behind the `tactus[agentcore]` extra.

## Status

| Part | State |
| --- | --- |
| `AgentCoreMemoryStorage`: checkpoints and policy history as AgentCore Memory events | Built and run on real AWS (us-east-2, 9 December 2026). |
| The runtime app (`tactus.adapters.agentcore.runtime_app`) | Built and run on real AWS as a direct-code deployment, no container. |
| `Human.*` that stops the run and resumes on a later invocation, with timeouts | Built and run on real AWS, including a timeout resumed by an EventBridge Scheduler schedule that the runtime created. |
| `Procedure.defer` resumed by EventBridge Scheduler | Built. See [Verification](#what-was-verified-on-real-aws). |
| `Procedure.await_children` with children that are other runtime sessions | Built. See [Verification](#what-was-verified-on-real-aws). |
| Least-privilege IAM roles | Built, and every permission tested by removing it. Policies are in [`docs/agentcore-iam/`](agentcore-iam/). |
| Not built | Long-running `/ping` sessions, decision logs from AgentCore Policy, and what a runtime session receives as an IAM agent identity. |

## The same procedure runs everywhere

The `.tac` file has no host in it. There is no AgentCore primitive, no Lambda primitive and no AWS import. A procedure written for the command line runs unchanged on a durable Lambda function and on AgentCore. What differs is the host: where the run's saved steps live, how a waiting run is continued, and what the machine around it can do.

| | Local (`tactus run`) | Durable Lambda ([`aws-durable`](DURABLE_LAMBDA.md)) | AgentCore Runtime (`agentcore`) |
| --- | --- | --- | --- |
| The same `.tac` file | Yes | Yes | Yes |
| Agents, tools, MCP, state | Yes | Yes | Yes |
| Author and operator Dogwood policy | Yes | Yes | Yes |
| Saved steps and replay | Storage backend (memory or file) | The Lambda durable execution service | AgentCore Memory events |
| Policy history across pauses | Storage backend | Saved with each step | One Memory event per policy event, readable as an audit trail |
| `Human.*` waits for a person | Terminal, IDE or channel | Durable callback, no compute while waiting | The run returns `WAITING_FOR_HUMAN`; you invoke the session again with the answer |
| Timeout on a person's answer | Handler decides | Callback timeout | A Scheduler schedule resumes the session; the default value is used |
| `Procedure.defer` | The process waits or exits | Durable wait, no compute | The run returns `WAITING_FOR_TIME`; a Scheduler schedule resumes it at that time |
| `Procedure.await_children` | Host callback you supply | Durable invokes of other functions | Other runtime sessions that report back to the parent |
| How a run is started | Command line | `lambda invoke` | `InvokeAgentRuntime` with a session id |
| How a waiting run continues | You rerun it | The service replays it | You invoke the same session id again with a `resume` list |
| Limits | None of its own | 30,000 operations, 100 MB, 1 MB per step | 100 KB per Memory event (chunked), 100 MB per invocation, 33 character session ids |
| Isolation | Your machine | One function instance | One microVM per session |
| Waiting costs | Your machine | No compute billed | No compute billed once the session idles |

Two things are not the same, and the difference is in the host, not in your procedure:

- The AgentCore adapter has no durable execution service under it. Tactus replays its own saved steps from Memory. A run whose host is lost mid-step repeats that step.
- A run that waits on AgentCore does not hold a connection. Each invocation returns an outcome, and the caller, a schedule, or another run, invokes the session again.

## Which controls each layer covers

Tactus checks a [policy](POLICY.md) inside the runtime, before an action happens, wherever it runs. AgentCore Policy decides at an AgentCore Gateway. They answer different questions, and both can apply to one run.

| Control | Tactus policy (in the runtime) | AgentCore Policy (at a Gateway) | AgentCore network mode |
| --- | --- | --- | --- |
| An agent's tool call | Yes | Only when the tool is reached through a Gateway | No |
| An MCP tool call | Yes | Yes, when the MCP server is a Gateway target | No |
| A model call | Yes | No | No |
| A sub-procedure call | Yes | No | No |
| A question to a person | Yes | No | No |
| Procedure code reading or writing a file through Tactus (`File.*`, `tactus.io`) | Yes | No | No |
| Rules over what already happened in the run | Yes, for the whole run, including across pauses | Yes, within one policy session, 24 hours at most | No |
| Whether the host can reach the network at all | No | No | Yes: PUBLIC, or a VPC you control |
| Code that goes around Tactus (raw sockets, Python code run from Lua) | Not blocked | Not blocked | Network only |

Tactus policy is a check on actions that pass through Tactus, not an operating system firewall. The hard boundary on AgentCore is the runtime's network mode and the execution role's IAM permissions.

To put AgentCore Policy in front of the tools a procedure uses, run those tools behind a Gateway and give the procedure the Gateway as an MCP server. AgentCore Policy then decides on every call, outside the procedure, and Tactus policy still decides first inside it. AgentCore has no API for asking it for a decision, so Tactus cannot call it for actions that do not pass through a Gateway.

## Deploying

The runtime is a direct-code deployment: a zip of Tactus and your procedure, no container.

DEPLOY_STEPS_PLACEHOLDER

## Invoking a procedure

The invocation payload is JSON. Every key is optional.

```json
{
  "input": {"topic": "the 2.0 release"},
  "resume": [],
  "parent": {"runtime_arn": "...", "session_id": "...", "child_id": "..."}
}
```

| Key | Meaning |
| --- | --- |
| `input` | The procedure's input table. |
| `resume` | A list of events for a run that is waiting. See [Continuing a waiting run](#continuing-a-waiting-run). |
| `parent` | Set by a parent run that started this session as a child. You do not write it yourself. |

The `runtimeSessionId` is the run. Use a new id for a new run and the same id to continue one. AgentCore requires at least 33 characters, so use a UUID. Invocations of one session run one at a time; a second one waits for the first.

Every invocation returns one outcome document:

| `status` | Other fields | Meaning |
| --- | --- | --- |
| `COMPLETED` | `result` | The procedure finished and returned `result`. |
| `FAILED` | `error` | The procedure raised an error. |
| `WAITING_FOR_HUMAN` | `request` | A `Human.*` call is waiting. `request` holds `request_id`, `request_type`, `message`, `options`, `timeout_seconds`, `expires_at` and `created_at`. |
| `WAITING_FOR_TIME` | `resume_at`, `continuation_key`, `reason` | A `Procedure.defer` is waiting until `resume_at`. |
| `WAITING_FOR_CHILDREN` | `children` | A `Procedure.await_children` is waiting. Each child has `id`, `terminal` and `status`. |

A failed run is an outcome with HTTP 200, not an HTTP error, so a caller or a schedule can tell a procedure failure from an infrastructure failure.

## Continuing a waiting run

Invoke the same session id with a `resume` list. The run replays its saved steps and continues from the first step that has no result.

| Event | Fields | Use it to |
| --- | --- | --- |
| `{"kind": "human_response", ...}` | `request_id`, `value` | Answer the `Human.*` call named by `request.request_id`. |
| `{"kind": "child_result", ...}` | `id`, `status` (`succeeded` or `failed`), `result` or `error` | Report a child's result. Children do this themselves. |
| none, `"resume": []` | | Replay without new information. A timer that came due, or a request timeout that passed. |

A person's answer, a timer, and a child's result can be sent in one list. An event kind that does not exist is an error.

If the runtime has `TACTUS_AGENTCORE_RUNTIME_ARN` and `TACTUS_AGENTCORE_SCHEDULER_ROLE_ARN` set, a run that returns `WAITING_FOR_TIME`, or `WAITING_FOR_HUMAN` with a timeout, creates a one-time EventBridge Scheduler schedule that invokes the session with `{"resume": []}` at that time. The schedule deletes itself afterwards. EventBridge Scheduler needs the payload as raw JSON text, not base64, and fires at least about a minute ahead.

### Children

```lua
local wait = Procedure.await_children({
    mode = "all",
    children = {
        {id = "alpha", payload = {count = 3}},
        {id = "beta", payload = {count = 4}, runtime_arn = "arn:aws:bedrock-agentcore:..."},
    },
})
```

Each child is another runtime session, on this runtime or on the runtime in `runtime_arn`. The first time the wait is reached, every child that has not been started is started with `payload` as its `input` and a `parent` link. A child that is started this way returns `{"status": "ACCEPTED"}` at once, keeps running in the background, and when it finishes invokes the parent session with a `child_result` event. `mode = "any"` continues as soon as one child is done.

## Specification: how a run is stored

This is the contract of `AgentCoreMemoryStorage`. A procedure is one Memory session. The actor is `tactus` unless you set another. The session id is the procedure id when that is a valid session id (letters, digits, `-` and `_`, at most 100 characters), and otherwise a readable prefix plus a SHA-256 digest of the procedure id.

Every record is one immutable Memory event with one JSON payload `{"content": ...}`, at most 102,400 bytes. The event metadata key `record_type` names the kind. Memory returns events newest first, so readers sort by the number in the record, never by position in the response.

| `record_type` | Content | Written when |
| --- | --- | --- |
| `snapshot_chunk` | `{"chunk_index": n, "text": "..."}`, metadata `snapshot_id` | Every time the saved steps, state or status change. |
| `snapshot_commit` | `{"snapshot_id", "chunk_count", "encoding"}` | After all chunks of a snapshot. |
| `policy_event` | `{"sequence_number", "record"}` | Every action the policy decided, with its verdicts. |
| `human_request` | `{"sequence_number", "record": {request_id, request_type, message, options, timeout_seconds, expires_at, created_at}}` | A `Human.*` call that has to wait. |
| `human_response` | `{"sequence_number", "record": {request_id, value, responded_at}}` | A `human_response` resume event. |
| `child_started` | `{"sequence_number", "record": {id}}` | A child was started. |
| `child_result` | `{"sequence_number", "record": {id, status, result or error}}` | A `child_result` resume event. |
| `parent_link` | `{"sequence_number", "record": {runtime_arn, session_id, child_id}}` | This session was started as a child. |

A snapshot is the whole procedure metadata (saved steps, state, status, waiting message) as JSON, compressed with zlib and base64 encoded (`encoding: "zlib+base64"`; `json` for an uncompressed one), split into chunks of 60,000 characters. A snapshot exists only when its commit event exists, so a reader that finds chunks without a commit ignores them. The newest commit wins. A save that would write the same document as the last save is skipped.

Guarantees you can rely on:

- A reader never sees half of a snapshot.
- Policy events, human records and child records come back in the order they were written.
- Events are never changed. A procedure's status moves forward by new snapshots, so an older snapshot still reads `RUNNING` after the run completed.
- Procedures are isolated: a session only reads its own events.

Limits you plan for: the memory resource expires events after the `eventExpiryDuration` you choose when you create it (7 to 365 days). A run that waits longer than that loses its saved steps. Writes to one session must come from one invocation at a time; the runtime enforces that for one microVM. Each saved step rewrites a snapshot, so the number of events grows with the number of steps. Compression keeps a typical snapshot to one chunk.
