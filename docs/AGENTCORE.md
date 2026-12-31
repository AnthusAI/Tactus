# Running a Procedure on Amazon Bedrock AgentCore

A Tactus procedure can run on [Amazon Bedrock AgentCore Runtime](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agents-tools-runtime.html) without any change to the `.tac` file. Each AgentCore runtime session is one run of the procedure. The run's saved steps and policy history are kept in [AgentCore Memory](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/memory.html), so a run that waits for a person, a timer or other runs can stop, release its compute, and continue later.

AgentCore is the supported AWS host for Tactus procedures, including reactive agents built from short runs ([REACTIVE_AGENTS.md](REACTIVE_AGENTS.md)). [Choosing a host and a durability model](CHOOSING_A_HOST.md) says when another host fits.

This page is written for procedure authors and operators. The adapter is optional: base Tactus never imports it, and everything it adds is behind the `tactus[agentcore]` extra.

## Status

| Part | State |
| --- | --- |
| `AgentCoreMemoryStorage`: checkpoints and policy history as AgentCore Memory events | Built and run on real AWS (us-east-2, 9 December 2026). |
| The runtime app (`tactus.adapters.agentcore.runtime_app`) | Built and run on real AWS as a direct-code deployment, no container. |
| `Human.*` that stops the run and resumes on a later invocation, with timeouts | Built and run on real AWS, including a timeout resumed by an EventBridge Scheduler schedule that the runtime created. |
| `Procedure.defer` resumed by EventBridge Scheduler | Built and run on real AWS: the schedule fired by itself and the run completed. |
| `Procedure.await_children` with children that are other runtime sessions | Built and run on real AWS with a parent and two children. |
| `tactus agentcore package`, `deploy`, `invoke`, `destroy` for Arm64 and x86_64 | Built and run on real AWS for both architectures. |
| A Policy block that forbids `File.write`, in a deployed runtime, with a real model call | Run on real AWS (OpenAI `gpt-6-luna`). |
| Least-privilege IAM roles | Built, and every permission tested by removing it. Policies are in [`docs/agentcore-iam/`](agentcore-iam/README.md). |
| Background runs that outlast one request (`"background": true`) | Built and run on real AWS (us-east-2, 12 December 2026): runs worked for 37.6 minutes and completed, one of them with nothing sent to its session until the end. |
| Built, not yet verified on AWS | Procedures a host resolves as data. Unit tests only. |
| Not built | A recorded outcome for a run the service cut off at its session lifetime, decision logs from AgentCore Policy, what a runtime session receives as an IAM agent identity, a repeatable acceptance suite, and the provider-neutral host contract in core. |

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

Install the extra and choose a bucket for the code (`deploy` creates it, tagged, if it does not exist), an execution role for the runtime, and (only if the procedure defers or has timeouts on `Human.*`) a scheduler role. Without a scheduler role, you can drop the `iam:PassRole` and `scheduler:*` statements from the runtime's permissions. The three roles are in [`docs/agentcore-iam/`](agentcore-iam/README.md).

AgentCore runs ordinary procedures: one invocation, one request, one outcome. A reactive procedure (`Procedure { mode = "reactive" }`, with `Inbox` and `On.event`) waits in one process for events, which an invocation cannot deliver, so `package` refuses it and a runtime that has one answers every invocation with `FAILED` and the same explanation. To build an event-driven agent on AgentCore, write an ordinary procedure that handles one event per run and deploy it with `--short-run-session`; see [Reactive agents from short runs](REACTIVE_AGENTS.md).

```bash
pip install "tactus[agentcore]"

tactus agentcore package examples/85-durable-long-running.tac --arch arm64 -o app.zip

tactus agentcore deploy app.zip \
  --procedure procs/85-durable-long-running.tac \
  --runtime-role arn:aws:iam::123456789012:role/tactus-agentcore-runtime-execution \
  --scheduler-role arn:aws:iam::123456789012:role/tactus-agentcore-scheduler \
  --bucket my-tactus-agentcore-code --region us-east-2 \
  --arch arm64 --env OPENAI_API_KEY

tactus agentcore invoke '{"input": {"topic": "the 2.0 release"}}'
tactus agentcore destroy
```

What each command does:

| Command | Effect |
| --- | --- |
| `package` | Installs Tactus and its dependencies as wheels for the chosen architecture and Python version into a zip, adds your procedure files under `procs/` and a `main.py` that starts the runtime app. It installs wheels only, so nothing is compiled on your machine. If a dependency has no wheel for the architecture, or a compiled file is for the other architecture, the build fails. It uses pip, or uv when the Python has no pip (a uv-made virtual environment). It checks that the zip contains the AgentCore adapter. The zip is about 90 to 100 MB and takes 20 to 60 seconds. |
| `deploy` | Uploads the zip, creates an AgentCore Memory resource, creates the runtime with that memory, its own ARN and the scheduler role in its environment, and waits until it is ready, printing each stage. It usually takes 5 to 10 minutes, most of it creating the memory. Everything is named `tactus_agentcore_<label>_<random>` (the memory `tactus_agentcore_mem_<label>_<random>`) (the label is `--name`, or the procedure's file name) and tagged `purpose=tactus-agentcore`; the prefix is fixed because the deployer policy in `docs/agentcore-iam/` allows only names that start with it. A failed deploy deletes what it created. It writes `agentcore-deployment.json` (or `--record`), and refuses to overwrite a record that already exists. |
| `update` | Uploads a new zip and points the runtime at it, keeping its memory, role and environment. Use it to change a deployed procedure, such as adding a `Policy` block, without a new runtime. Sessions already running finish on the old code; new sessions get the new code. A session stays running between invocations while its microVM is warm (up to the runtime's idle timeout, 15 minutes by default), so the next message to an active short-run session may still run the old code, without a policy you just added. Pass `--stop-session <id>` to `update` (repeatable), or run `stop-session` for each such session afterwards; its state, conversation and policy history are in Memory, so nothing is lost. It takes 1 to 5 minutes. Pass `--procedure` to run a different file from the zip. |
| `stop-session` | Ends a running session (`--session <runtimeSessionId>`) so its next invocation starts on the current code. Use it after `update`. |
| `logs` | Prints the runtime's CloudWatch lines from the last `--since` minutes (60 by default). `--policy` keeps only `[POLICY]` lines (denials and policy warnings); `--session` keeps one session's lines. |
| `policy-history` | Prints a session's policy history from AgentCore Memory, oldest first: each decision with its action, arguments and verdict per layer, and each outcome. `--session` is the `runtimeSessionId` you invoked with; `--denied` keeps only denials. |
| `invoke` | Sends a payload to the runtime and prints the outcome. A new session id is made unless you pass `--session`. It makes one attempt and waits up to 15 minutes for the answer; it does not retry, because a retry would run the procedure's actions again. |
| `destroy` | Deletes the runtime, memory and uploaded code named in the record, and the bucket only if this deployment created it and it is now empty (a bucket you made, or one another deployment created, is kept). It removes the record when everything is gone; run again with no record, it says there is nothing to delete. If something cannot be deleted, it says what, and rewrites the record to list only what is left, so running it again finishes the job. It also deletes the tick schedule first, and then the runtime's log groups (`/aws/bedrock-agentcore/runtimes/<runtime id>-*`); a log group that is already gone is not an error. |
| `tick-schedule` | `--pause` or `--resume` the recurring tick schedule that `deploy --tick-every-minutes` created, without deleting it. |

Add `--short-run-session` to `deploy` to run a reactive agent from short runs: every invocation of a runtime session becomes one short run, and the session keeps its State, conversation history and policy history between invocations in AgentCore Memory. See [Reactive agents from short runs](REACTIVE_AGENTS.md#agentcore-the-default-aws-host-for-agents). It sets `TACTUS_SHORT_RUN_SESSION=true` in the runtime's environment, and `TACTUS_SAVED_HISTORY_MESSAGE_LIMIT` (default 100) bounds the saved messages per agent. The runtime also stamps the current time, in seconds, into the procedure input named by `TACTUS_CLOCK_INPUT_NAME` (default `now_epoch`) when an invocation does not carry one, so a scheduled tick needs no clock of its own.

In Memory, a short-run session is stored under the procedure id, which is `<procedure file name without .tac>-<your runtime session id>`, for example `87-short-run-support-agent-<session id>`. Read it with boto3 (`list_events` on the Memory resource, actor `tactus`); the AWS CLI shows the JSON payloads as unknown members.

Notes:

- To package a host application around Tactus, add its requirements with `--requirement` (repeat it) and name its application with `--entry-point module:attribute`, a `BedrockAgentCoreApp` that one of the packaged requirements provides: `tactus agentcore package -r "my-host[tools]==1.2.3" --entry-point my_host.runtime:app -o app.zip`. `main.py` then starts that application in place of the Tactus runtime app, and procedure files are optional, for a host that loads procedures itself.
- `--manylinux 2_28` also accepts wheels built for glibc 2.28, for a dependency that publishes no older wheel. The default, `2_17`, accepts only `manylinux2014` wheels.
- `package` prints the zip's size and its unpacked size against AgentCore's limits for a direct-code deployment (250 MB zipped, 750 MB unpacked) and fails when either is exceeded.
- `--arch` is `arm64` (the default) or `x86_64`. It selects the wheels and sets the runtime's CPU architecture, which cannot change after the runtime is created. The procedure is the same for both. Arm64 costs about 15% less per hour.
- `--env NAME` copies a variable from your shell into the runtime's environment, such as a model key. The value is never printed or written to the deployment record. It stays on the runtime until the runtime is deleted.
- When Tactus runs from a source checkout (an editable install), `package` builds a wheel of that checkout and packages it, so the runtime runs the same code you do. Otherwise it packages the installed release from PyPI. To package something else, pass a pip requirement with `--tactus`, such as `--tactus "tactus[agentcore] @ file:///path/to/tactus-<version>-py3-none-any.whl"`.
- The service does not delete a runtime's log groups, so `destroy` does: it lists the groups whose names start with `/aws/bedrock-agentcore/runtimes/<runtime id>-` and deletes each. The deployer role needs `logs:DescribeLogGroups` and `logs:DeleteLogGroup` for that (see `docs/agentcore-iam/`). If a deletion fails, the record keeps the runtime id in `log_groups_pending_deletion_for_runtime_id` so running `destroy` again retries it.
- To smoke-test a deployed procedure without a model key, deploy with `--env TACTUS_MOCK_MODE` (with `TACTUS_MOCK_MODE=1` set in your shell): the runtime then answers agents from the procedure's `Mocks {}` block, as `tactus run` does. Do not leave it set on a runtime that should call a model.
- To give the runtime a model key, set it in your shell and pass its name: `--env OPENAI_API_KEY`. The value goes into the runtime's environment and is never printed or saved in the record. To keep the key out of the runtime's configuration, store it in Secrets Manager as a plain string, export `TACTUS_MODEL_KEY_SECRET_ID=<secret name>` and pass `--env TACTUS_MODEL_KEY_SECRET_ID` instead: the runtime reads the secret once when it starts and puts the value in `OPENAI_API_KEY`. The execution role then needs `secretsmanager:GetSecretValue` on that secret. For a `Decision` with `provider = "typesafe"`, pass `--env TYPESAFE_API_KEY`, or `--env TACTUS_TYPESAFE_KEY_SECRET_ID` to read it from a secret the same way.
- Policy denials are written to the runtime's log group as `[POLICY] deny ...` lines. `tactus agentcore logs --policy` prints them. The full policy history of a run is in AgentCore Memory under the session id `<procedure file name without .tac>-<runtimeSessionId>`; `tactus agentcore policy-history --session <runtimeSessionId>` prints it (older AWS CLI versions cannot print Memory payloads).
- The runtime's code directory is read-only. A procedure that writes files must write under `/tmp`.
- A procedure's own `Policy` block, an operator policy packaged with `package --operator-policy FILE` (checked against each procedure when you package, and applied to every run), and the runtime role's IAM permissions limit what a procedure can do. See [Which controls each layer covers](#which-controls-each-layer-covers).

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

## A host that stores procedures as data

The packaged runtime runs one procedure file. A host application that keeps procedures in its own store, and loads the published version when an invocation arrives, builds the runtime app itself and gives it a resolver instead of a file:

```python
from tactus.adapters.agentcore.runtime_app import build_runtime_app
from tactus.session import ProcedureSource


def published_procedure_for(payload, runtime_session_id):
    procedure_id = payload["procedure_id"]
    version_label, source_text = load_published_version(procedure_id)
    return ProcedureSource(procedure_id, version_label, source_text)


app = build_runtime_app(
    None,
    procedure_source_resolver=published_procedure_for,
    memory_id=MEMORY_ID,
    short_run_session=True,
)

if __name__ == "__main__":
    app.run()
```

Package that module as the entry point with `tactus agentcore package --entry-point`. The resolver is called for every invocation with the payload and the runtime session id.

The run belongs to the runtime session id alone, so one session can run successive versions of a procedure and keep its State, conversation and policy history. A waiting run resumes only on the source it started on: an invocation that resolves different source gets a FAILED outcome whose error names both versions, and the waiting run is left as it was. To let the new version finish the old run, send `"accept_changed_procedure_version": true` in the payload. The procedure id, version label and source hash of a waiting run are stored with its checkpoints.

Not verified on real AWS yet: this path has unit tests only.

## Runs longer than 15 minutes

One invocation is one request, and the service allows a request 15 minutes. A run that may work longer is started in the background:

```json
{"background": true, "input": {"topic": "..."}}
```

The invocation answers `{"status": "ACCEPTED"}` at once. The run goes on in a worker thread, and the app answers `HealthyBusy` on `GET /ping` for as long as it works, which is what tells the service to keep the session alive (up to the service's session lifetime, 8 hours at the time of writing). When the run ends, its status is stored with its checkpoints.

To learn how it ended, either invoke the same session with `{"status_query": true}`, which answers `{"status": ..., "saved_steps": n}` and runs nothing (`RUNNING` while the run is working), or pass `background_outcome_listener` to `build_runtime_app`: it is called with the session id and the full outcome document, result included, so a host can put the outcome on its own queue. A status query does not return the result.

A second background invocation of a session that is still working answers `{"status": "RUNNING"}` and starts nothing.

If the session ends while a run is working (the service's lifetime, or a restart), the run records no outcome and a status query keeps answering `RUNNING` with the steps saved so far. Invoke the session again to resume it: saved agent turns and tool calls are replayed, not repeated. Recording an outcome that names the limit is not built yet.

Verified on real AWS on 12 December 2026 in us-east-2: a background run worked for 37.6 minutes (2,256 seconds), with status queries every 5 minutes answering `RUNNING`, and ended `COMPLETED` with 80 saved steps. Those status queries are themselves requests to the session, so a second run the same day was sent nothing after its start request: it worked for 2,255 seconds, past the runtime's 900-second idle timeout, and the first status query, 45 minutes after the start, answered `COMPLETED` with 80 saved steps. The busy ping alone keeps the session alive.

## Continuing a waiting run

Invoke the same session id with a `resume` list. The run replays its saved steps and continues from the first step that has no result. Agent turns, model calls, `Human.*` calls, `Step.checkpoint` and direct tool calls (`issue_refund({...})`) are saved steps: on replay they return their saved result and are not performed again. Other Lua code runs again, so keep side effects inside a tool or `Step.checkpoint`.

The `request_id` to answer is in the outcome's `request.request_id`; copy it from there rather than building it. To handle a stream of events, prefer [short-run sessions](REACTIVE_AGENTS.md), one invocation per event, over a loop of `Human.input` waits: each resume replays the whole loop so far.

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
| `snapshot_chunk` | `{"chunk_index": n, "text": "..."}`, metadata `snapshot_id` | A full snapshot is needed: the first save of a session, or when the deltas since the last snapshot have outgrown it. |
| `snapshot_commit` | `{"snapshot_id", "chunk_count", "encoding"}` | After all chunks of a snapshot. |
| `snapshot_delta` | `{"snapshot_id", "delta_sequence", "encoding", "text"}`, metadata `snapshot_id` | Every other time the saved steps, state or status change. Holds only what changed since the previous save. |
| `policy_event` | `{"sequence_number", "record"}` | Every action the policy decided, with its verdicts. Records whose `record_type` is `policy_fingerprints` note which policy (a fingerprint per layer) was in force from that point on. |
| `human_request` | `{"sequence_number", "record": {request_id, request_type, message, options, timeout_seconds, expires_at, created_at}}` | A `Human.*` call that has to wait. |
| `human_response` | `{"sequence_number", "record": {request_id, value, responded_at}}` | A `human_response` resume event. |
| `child_started` | `{"sequence_number", "record": {id}}` | A child was started. |
| `child_result` | `{"sequence_number", "record": {id, status, result or error}}` | A `child_result` resume event. |
| `parent_link` | `{"sequence_number", "record": {runtime_arn, session_id, child_id}}` | This session was started as a child. |
| `invocation_input` | `{"sequence_number", "record": {input}}` | The input of an invocation, so a resume without input runs with it. |

To read them, list the session's events (the session id is `<procedure file name without .tac>-<runtimeSessionId>`, the actor `tactus`) and take each event's `payload[0]["blob"]` or `payload[0]["json"]["content"]`, depending on the SDK version:

```python
import boto3
client = boto3.client("bedrock-agentcore", region_name="us-east-2")
events = client.list_events(memoryId=MEMORY_ID, actorId="tactus", sessionId=SESSION_ID,
                            includePayloads=True, maxResults=100)["events"]
for event in events:
    print(event["metadata"].get("record_type"), event["payload"][0])
```

A snapshot is the whole procedure metadata (saved steps, state, status, waiting message) as JSON, compressed with zlib and base64 encoded (`encoding: "zlib+base64"`; `json` for an uncompressed one), split into chunks of 60,000 characters. A snapshot exists only when its commit event exists, so a reader that finds chunks without a commit ignores them. The newest commit wins.

A delta is a JSON document, compressed the same way when that is smaller, with the parts that changed since the previous save: `fields` (`replay_index`, `status`, `waiting_on_message_id`), `execution_log` (the new length and the `[position, entry]` pairs that were added or rewritten, so a shortened log is a smaller length), and `state`, `lua_state` and `agent_histories` (each as `set` values and `removed` keys). A delta belongs to the snapshot named in its `snapshot_id` and is ordered by `delta_sequence`, counting from 0. To load a session, a reader takes the newest committed snapshot, lists the events with that `snapshot_id`, and applies the deltas in sequence order. It stops at the first missing sequence number, and when one sequence number was written twice the newest write wins. A save that would change nothing writes nothing. Sessions stored before deltas existed hold only snapshots and load unchanged; their next save writes a delta on top of the old snapshot.

A new full snapshot is written, instead of a delta, when the deltas since the last snapshot would total more than the snapshot itself (at least 8,000 characters), when there are already 200 of them, or when one delta would not fit in one event. Rewriting at a doubling threshold keeps the bytes written close to linear in the number of saved steps, and the event count bounded by the cap keeps loading fast.

A run's status is saved with every outcome: `RUNNING` when an invocation starts (short-run sessions skip this, because the runtime reads the previous status to tell a paused run from a finished one), then `COMPLETED`, `FAILED`, `WAITING_FOR_HUMAN` (with `waiting_on_message_id` set to the request id), `WAITING_FOR_TIME` or `WAITING_FOR_CHILDREN`. A run whose host crashed mid-invocation reads `RUNNING`. `AgentCoreMemoryStorage.read_procedure_status(procedure_id)` returns the current status, the waiting message id and the number of saved steps, or `None` when the session has no saved state. Replaying a completed session again repeats its saved steps as before and ends `COMPLETED` again.

Guarantees you can rely on:

- A reader never sees half of a snapshot. A delta is one event, so it is either there or it is not, and a crash while a new snapshot is being written leaves the previous snapshot and its deltas as the current state.
- Policy events, human records and child records come back in the order they were written.
- Events are never changed. A procedure's status moves forward by delta events (or a new snapshot), so the newest snapshot alone can still read an older status; read it through the snapshot's deltas.
- Procedures are isolated: a session only reads its own events.

Limits you plan for: the memory resource expires events after the `eventExpiryDuration` you choose when you create it (7 to 365 days). A run that waits longer than that loses its saved steps. Writes to one session must come from one invocation at a time; the runtime enforces that for one microVM. A saved step writes one small delta event, so the number of events grows with the number of steps, and a full snapshot is rewritten only when the deltas have outgrown it.

## What was verified on real AWS

All runs were on 9, 10 and 12 December 2026 in one account in us-east-2, through the least-privilege deployer role, and everything created was deleted afterwards.

| Behavior | Result |
| --- | --- |
| Deploy with `package` and `deploy`, Arm64 and x86_64 | Both worked. `platform.machine()` inside the runtime reported `aarch64` and `x86_64`. |
| Invoke, two calls on one session and one on a new session | `COMPLETED`; the second call on a session replays from Memory. |
| Cold start and warm call | A runtime that only sums numbers: about 3 to 5 seconds cold and under one second warm, measured on the server. With a real model and the OpenAI client imported, the first call took about 20 seconds, almost all of it start-up and imports, and the model call itself took about 2 seconds. |
| `Human.approve` | Returned `WAITING_FOR_HUMAN`; a `human_response` resume completed the run. |
| Approval timeout | The runtime created a Scheduler schedule; it fired with no one invoking and the run completed with the default value about 15 seconds after the schedule time. |
| `Procedure.defer` | `WAITING_FOR_TIME`; the schedule fired by itself and the run completed. |
| `Procedure.await_children` | A parent and two children as three sessions; both children reported back and the parent completed. |
| A real model call with `gpt-6-luna` | Answered, and the agent turn was replayed from its checkpoint on the second call, with no second model call recorded. |
| `Policy` forbidding `File.write` in the runtime | Denied with `Denied by policy`. The same procedure without the policy wrote the file. |
| Lua `io`, `os.execute` and `require("socket")` | Not available, with or without a policy. |
| Runtime role reading another memory | Denied by IAM. |
| A background run longer than one request (12 December) | `ACCEPTED` at once; seven status queries, one every 5 minutes, answered `RUNNING`; the run completed after 37.6 minutes with 80 saved steps (40 `gpt-6-luna` turns and 40 tool calls of 55 seconds each). Memory held 131 events for it. The procedure's own `Log.info` lines did not reach CloudWatch. |
| A background run that nobody queries (12 December) | `ACCEPTED`, then nothing was sent to the session. The log shows the task completing after 37.6 minutes, longer than the runtime's 15-minute idle timeout. One status query 45 minutes after the start answered `COMPLETED` with 80 saved steps. The runtime log shows no invocation between the start request and that query. |

Problems found by these runs and fixed: a resume that carried no input lost it (the first invocation's input is now stored and reused); a child's accepted response was blocked by its own work (children now run in a worker thread); a procedure that started itself recursively created hundreds of sessions (children are now limited to a depth of 3 and 20 children per wait); and `destroy` failed when two deployments shared a bucket and could not be repeated.

Not verified: a run the service cuts off at its session lifetime, what AgentCore Policy's decision log contains, what a runtime session receives under the IAM agent identity preview, and a real bill.

## Choosing between Lambda and AgentCore

Rates read on 9 December 2026 for us-east-1. Check the [AgentCore](https://aws.amazon.com/bedrock/agentcore/pricing/) and [Lambda](https://aws.amazon.com/lambda/pricing/) pricing pages before you budget.

| | Arm64 | x86_64 |
| --- | --- | --- |
| AgentCore CPU, per vCPU-hour | $0.1276 | $0.1505 |
| AgentCore memory, per GB-hour | $0.0169 | $0.0199 |
| Lambda duration, per GB-second | $0.0000133334 | $0.0000166667 |

AgentCore bills per second from the time the session is ready. It does not bill CPU while the session waits on I/O, such as a model call, and it reclaims memory after 120 seconds idle. Lambda bills the whole duration of a running step. Durable functions add $8.00 per million operations and $0.25 per GB written. AgentCore Memory bills each event at a 12 KB minimum, $1.00 per GB.

An illustration, not a measured bill: a ten-minute run with 30 seconds of CPU, the rest spent waiting on a model, with 2 GB of memory on Arm64.

| Host | Arithmetic | Cost |
| --- | --- | --- |
| AgentCore | 30 s of 1 vCPU, plus 600 s of 2 GB | about $0.0067 |
| Lambda durable | 600 s of 2 GB, plus 20 operations | about $0.016 |

Choose AgentCore when runs spend most of their time waiting on models or tools, when you want a managed per-session sandbox, a Gateway with AgentCore Policy in front of your tools, or Memory and identity from the same service. Choose Lambda when runs are short and CPU-bound, when you want the service to own durability and replay, or when your tools already run as Lambda functions. A run that waits a day for a person costs close to nothing on either.

## Multi-tenant deployments

By default every caller of a deployment shares one key space, so two tenants that use the same session id read and overwrite the same state. To serve several tenants from one table or Memory resource, give each store a tenant scope that the host chooses from its own authenticated context.

How to set it:

- Constructors: `DynamoDbSessionStorage(table, tenant_scope=...)`, `AgentCoreMemoryStorage(memory_id, tenant_scope=...)`, `DynamoDbReactiveStore(table, inbox_id, tenant_scope=...)`, `DynamoDbSessionLock(table, tenant_scope=...)` and `FileStorage(storage_dir, tenant_scope=...)`. A scope is a plain identifier (letters, digits, `.`, `_`, `-`); AgentCore scopes may not contain `.`.
- Lambda short-run handler: set `TACTUS_TENANT_SCOPE` for a function that serves one tenant, or set `TACTUS_TENANT_SCOPE_EVENT_FIELD` to the name of a message field that a trusted upstream (an authorizer, or the producer that owns the queue) fills in. Name a field only when the end caller cannot write it.
- Reactive Lambda handler: set `TACTUS_TENANT_SCOPE`.
- AgentCore runtime: set `TACTUS_TENANT_SCOPE` for a runtime that serves one tenant, or set `TACTUS_TENANT_SCOPE_SESSION_DELIMITER` so the tenant is the part of the runtime session id before that delimiter. Use the delimiter only when your front door builds session ids from the authenticated tenant and callers cannot invoke the runtime directly with their own session ids.
- Set `TACTUS_REQUIRE_TENANT_SCOPE=1` (or pass `require_tenant_scope=True`) so a store or handler refuses to start without a scope.

Keys are `tenant#<scope>#session#<id>` in DynamoDB, a per-scope actor id in AgentCore Memory, and a `tenants/<scope>` subdirectory for files. Keys are built from separately validated parts, so an id a caller supplies cannot name another scope. A store without a scope keeps the old keys and logs a one-time warning.

What this guarantees: stores built with different scopes never read or write each other's records, even when session ids collide. What it does not: it does not authenticate anyone (the host must choose the scope from verified identity), does not encrypt or separate data at the AWS level (use separate tables, Memory resources or IAM conditions on the key prefix when tenants must be isolated from the operator's own roles), and does not scope anything outside these stores, such as logs, queues and model provider accounts. Existing unscoped data is not migrated.

## Limits

| Limit | Value |
| --- | --- |
| One Memory JSON event | 102,400 bytes; larger snapshots are split into chunks, and a saved step too large for one delta event is written as a full snapshot |
| Deltas per snapshot | At most 200, or until they outgrow the snapshot; a load reads the snapshot and its deltas |
| Memory event lifetime | 7 to 365 days, chosen when the memory is created; a run that waits longer loses its saved steps |
| One invocation payload | 100 MB |
| Session id | At least 33 characters |
| A wait for children | At most 20 children, nested at most 3 deep |
| Direct-code zip | About 90 to 100 MB for Tactus with its dependencies |
| Code directory | Read-only; write under `/tmp` |
| Resume schedule | Created at least about a minute ahead; fires within about 15 seconds of its time |

## Installing

```bash
pip install "tactus[agentcore]"
```

The extra adds `boto3` and `bedrock-agentcore`. Base Tactus never imports them.

## See also

- [Running a Procedure as an AWS Lambda Durable Function](DURABLE_LAMBDA.md)
- [Policy](POLICY.md)
- [IAM policies for the AgentCore adapter](agentcore-iam/README.md)

## Recurring ticks for a short-run agent

A reactive agent built from short runs needs something to wake it on a timer. `deploy` can create that: pass `--tick-every-minutes N` and `--tick-session-id <id>` together with `--scheduler-role`, and an EventBridge Scheduler schedule named `tactus-tick-<deployment name>` invokes the runtime, in that session, every N minutes with `{"input": {"kind": "tick"}}`. The session id is the agent's identity and must be at least 33 characters, as AgentCore requires. The schedule uses the same universal target as the resume schedules, with the payload as raw JSON text. A tick is not retried when an invocation fails, so a slow run does not stack up repeated ticks.

```bash
tactus agentcore deploy desk.zip --procedure procs/desk.tac --short-run-session \
  --runtime-role ... --scheduler-role ... --bucket ... --region us-east-2 \
  --tick-every-minutes 5 --tick-session-id support-desk-0000000000000000000000000001

tactus agentcore tick-schedule --pause
tactus agentcore tick-schedule --resume
```

The schedule's name is recorded in `created_schedule_names` in the deployment record, and `destroy` deletes it before the runtime. Tick schedules use the prefix `tactus-tick-` and the runtime's resume schedules use `tactus-resume-`, so cleaning up one kind never touches the other.
