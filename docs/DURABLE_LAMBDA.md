# Running a Procedure as an AWS Lambda Durable Function

A Tactus procedure that waits for a person, waits for a date, or simply runs for a long time can run as an [AWS Lambda durable function](https://docs.aws.amazon.com/lambda/latest/dg/durable-functions.html). You do not change the procedure to do this. Finished steps are saved, so when the function is paused and later resumed, they are not run again. While the function waits, no compute is billed.

This page is written for procedure authors and operators. It describes how the feature works from the outside: what you write, what you deploy, and what you can rely on.

## Status

The adapter described on this page is built. It runs procedures with human approvals, timed waits and child waits locally under the SDK's test runner, and the example stack deploys it.

| Part | State |
| --- | --- |
| The procedure side: [`examples/85-durable-long-running.tac`](../examples/85-durable-long-running.tac) and its specifications | Done. Runs locally with `tactus test --mock`. |
| This page | Done. |
| The adapter in `tactus.adapters.aws_durable`: checkpointed steps and `Procedure.run` sub-procedures (saved steps and child contexts), the 1 MB step-result check, and replay tests that run locally without AWS credentials | Done (task A2). |
| The mapping of `Human.*`, `Procedure.defer` and `Procedure.await_children` onto durable callbacks, waits and invokes | Done (task A3), with local replay tests for callback success and timeout, response schema checks, timed waits, continuation conflicts, and all/any child waits. An approval notice carrying the `callback_id` goes to a pluggable `ApprovalDispatcher` (it logs by default and takes your own handlers). The example stack's approval endpoint forwards answers to the callback (see below). |
| Policy history stored and restored across pauses on Lambda | Done (task A4). The history each saved step recorded is saved with that step's result and put back, with its original timestamps, when the step is replayed. The policy layer fingerprints are saved in their own step. Resuming under a changed policy fails closed unless `accept_changed_policy` is set, and it must be set again on every later resume. Replay tests with a pause of hours run locally. The policy behavior itself is described in [Pausing and resuming](POLICY.md#pausing-and-resuming). |
| The `tactus[aws-durable]` extra | Done. Installs the durable execution SDK; base Tactus never imports it. |
| The CDK stack and the approval endpoint (`deploy/aws-cdk/` in [AnthusAI/Tactus-examples](https://github.com/AnthusAI/Tactus-examples)) | Built (task A5) and run on real AWS (us-east-2, 9 December 2026): deploy, invoke through the `live` alias, approval through the endpoint, the timed wait, and the callback timeout all worked. The drafting agent step with a real model also ran once and was not repeated on replay. Not yet run on AWS: executions that last for days. See the stack's README for the exact list. |
| `tactus.adapters.aws_durable.lambda_handler`, the ready-made Lambda entry point | Done (task A5). |

## What stays the same

The `.tac` file has no AWS in it. There is no Lambda primitive, no callback primitive, no AWS import, and no configuration of the function inside the procedure. The same file runs from the command line, in a worker, and as a durable function. Take a look at [`examples/85-durable-long-running.tac`](../examples/85-durable-long-running.tac):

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

## Limits you must plan for

AWS limits durable executions, and none of these can be raised:

| Limit | Value |
| --- | --- |
| Durable operations in one execution | 30,000 |
| Total persisted data in one execution | 100 MB |
| Saved result of one step | 1 MB |
| Pause and resume requests in one execution | 1,000 |

Tactus does not roll a run over into a new execution when it reaches these limits. That is out of scope for the first version. A run that goes past one fails, and the function reports which limit it reached. Design long loops so that they stay under the limits. For example, process a long list in batches and make each batch its own execution.

### Keeping a saved step under 1 MB

The saved result of a step is stored whole, so the result of an agent turn or a tool call must be small. A long conversation transcript is the usual cause of trouble, because it grows with every turn.

- Return what the next step needs, not everything the step saw. Return a summary, an identifier, or the path of a stored file, not the whole text.
- Do not pass a whole conversation or a large document through procedure state between steps. Keep it outside the run (in a bucket, say) and keep the reference.
- Cap tool results. A tool that reads a file or a web page should return an excerpt.
- Count the operations. Every agent turn, tool call, and wait is a durable operation, so an agent that loops many times in one step uses up the 30,000 quickly.

The adapter checks the size of each result before it saves it. If a result is too big, the run fails with a message that names the step and the size, rather than failing deep inside the SDK.

## Deploy, run, approve, and tear down

The commands below belong to the example stack in [AnthusAI/Tactus-examples](https://github.com/AnthusAI/Tactus-examples) under `deploy/aws-cdk/`, which has its own README with every option. You need an AWS account with credentials configured, Docker running, Node.js, and a current AWS CDK CLI (`npm install -g aws-cdk@latest`).

### Your own handler

The stack uses the ready-made entry point `tactus.adapters.aws_durable.lambda_handler.handler`. Package your `.tac` file with `tactus[aws-durable]` and set the function handler to that path. Set `TACTUS_PROCEDURE_PATH` to the file (a relative path resolves against `LAMBDA_TASK_ROOT`). The invocation event is the procedure input. To send each approval notice to your own channel, set `TACTUS_APPROVAL_HANDLER` to `package.module:callable`; the callable receives an `ApprovalNotice`. If you need more control, call `create_durable_handler` yourself.

### Deploy

```bash
git clone https://github.com/AnthusAI/Tactus-examples
cd Tactus-examples/deploy/aws-cdk
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cdk bootstrap
cdk deploy -c openai_secret_id=<name of a Secrets Manager secret holding your OpenAI key>
```

The CDK command-line tool must be at least as new as the `aws-cdk-lib` package from `requirements.txt`, or `cdk` stops with a "Cloud assembly schema version mismatch" error. Upgrade it with `npm install -g aws-cdk@latest`. Until a Tactus release contains the durable adapter, add `-c tactus_requirement="tactus[aws-durable] @ git+https://github.com/AnthusAI/Tactus@feature/durable-lambda-track-a"` to the `cdk deploy` command.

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

Durable functions are invoked by a version or alias, not by the bare name (listing executions is the reverse: it takes the bare function name and rejects an alias). The payload is the procedure's input. The execution runs the drafting turn, then pauses at the approval and stops costing compute. List the executions to find it and its state:

```bash
aws lambda list-durable-executions-by-function --function-name "<FunctionName>"
```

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

## Installing

Tactus does not depend on AWS. The durable execution SDK is an optional extra:

```bash
pip install "tactus[aws-durable]"
```

Without the extra, no module in Tactus imports anything from AWS. Local replay tests for the adapter run in CI against the SDK's testing package, without an AWS account or credentials.

## See also

- [Durability](DURABILITY.md): checkpoint and replay, `Procedure.defer`, `Procedure.await_children`
- [Policy](POLICY.md#pausing-and-resuming): policy history across a pause
- [BDD testing](BDD_TESTING.md): writing and running specifications in mock mode
