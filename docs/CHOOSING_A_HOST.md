# Choosing a host and a durability model

Three questions are easy to confuse, and they have independent answers.

1. **Where does the procedure run?** On your machine, on AWS Lambda, or on Amazon Bedrock AgentCore. This is the **host**.
2. **Does a single run need to pause and resume?** For a person's approval, for a date, for child procedures. This is **durability**.
3. **Does the agent react to events over time?** Emails, webhooks, clock ticks. This is a **reactive agent**, and it is built from **short runs**: one run per event.

The same `.tac` file runs on every host, and none of the three questions changes the procedure's code.

**On AWS, short runs on Amazon Bedrock AgentCore are the supported way to run Tactus procedures** (decided 11 December 2026). That covers ordinary procedures and reactive agents. A Lambda durable function remains for a single run that pauses for days. A reactive procedure inside one long-lived durable execution is a demonstration, not a supported design.

## The short answer

| If you are building | Use | Read |
| --- | --- | --- |
| An agent that reacts to events over days or months | Short runs: one run per event, with a session | [REACTIVE_AGENTS.md](REACTIVE_AGENTS.md) |
| Any agent or LLM-heavy procedure on AWS | AgentCore | [AGENTCORE.md](AGENTCORE.md) |
| A procedure that pauses for days for a person or a date, on AWS | A Lambda durable function | [DURABLE_LAMBDA.md](DURABLE_LAMBDA.md) |
| A light event handler wired to SQS, S3 or DynamoDB triggers | Plain Lambda | [REACTIVE_AGENTS.md](REACTIVE_AGENTS.md#plain-lambda) |
| A process you run and watch yourself, with rules you can inspect and dry-run | A reactive procedure (`Procedure { mode = "reactive" }`) | [REACTIVE_PROCEDURES.md](REACTIVE_PROCEDURES.md) |
| A script or a batch job | `tactus run`, anywhere | [README](../README.md) |

## Hosts

| | Local | Plain Lambda | Lambda durable function | AgentCore Runtime |
| --- | --- | --- | --- | --- |
| Run length | Unlimited | One invocation, up to Lambda's function timeout (AWS lists 30 minutes on 11 December 2026) | Pauses for days; see the quotas in [DURABLE_LAMBDA.md](DURABLE_LAMBDA.md) | Up to 8 hours per session |
| Billed while waiting on a model | Your machine | Yes, you pay for the duration | Yes, while running | No CPU billing while the agent waits |
| A run that waits days for a person | You keep the process or rerun it | Not supported | Native: pauses and costs nothing | Tactus checkpoints plus a scheduler resume it |
| Memory between runs | File storage | DynamoDB table | The service's saved steps | AgentCore Memory |
| Native triggers | Cron, scripts | SQS, S3, DynamoDB, API Gateway and more | The same, through an alias | HTTP invocation, EventBridge Scheduler |
| Built in | Nothing | Nothing | Replay of finished steps | Memory, Gateway with policy, identity |
| Cold start | None | Very short | Very short | Seconds, because each session has its own sandbox (measured in [AGENTCORE.md](AGENTCORE.md)) |
| Availability | Anywhere | Most AWS regions | Many regions since April 2026, still fewer than plain Lambda | Fewer regions than Lambda; check yours before you choose |

**AgentCore is the default AWS host for agent procedures.** Agents spend most of their time waiting on a model or a tool, and AgentCore does not bill for CPU during that wait. A session can run for eight hours, and Memory, a Gateway with policy, and identity come with the service. That suits short-run reactive agents and most LLM-heavy procedures.

**Lambda durable functions are for workflows with long pauses.** When a step must stop partway through, keep its local context, and continue days later without paying while it waits, durable functions do that natively. AgentCore resumes a paused run from Tactus checkpoints and a scheduler instead, which works but is not native replay.

**Plain Lambda is for lightweight event handlers.** If an event arrives from SQS or S3 and a run takes seconds, a plain function with native triggers and very short cold starts is the simplest thing.

## Durability

Durability means a single run can stop and continue without redoing finished work. It has nothing to do with whether an agent reacts to events.

A procedure needs it when it calls `Human.approve` or another `Human.*` request, `Procedure.defer` (wait until a date), or `Procedure.await_children` (wait for external child runs). Finished steps are saved. When the run resumes, a saved model turn or tool call is returned from the save, so the model is not called again and a tool does not fire twice.

It works on every host: the command line and AgentCore resume from Tactus checkpoints, and Lambda durable functions resume natively. A procedure that never pauses does not need durability at all.

## Reactive agents

A reactive agent needs three things: memory of what happened, a clock for timers, and a rule that one event at a time is handled. A series of short runs supplies all three with a store, a scheduler and a lock, and no process stays alive. This is the recommended design for almost every reactive agent. See [Reactive agents from short runs](REACTIVE_AGENTS.md).

Two other designs exist, for narrower reasons:

- A **reactive procedure** (`Procedure { mode = "reactive" }` with `On.event`, `On.timer`, `On.silence` and `Outbox`) is one process that stays up and runs rules. Its rules are inspectable, dry-runnable and testable without a model, and it keeps Lua locals in memory. Choose it when you run and watch the process yourself, or want rule-level tooling. A reactive procedure can also run as a Lambda durable function that sleeps between events, as a demonstration: one execution lasts weeks to months and rollover is not planned. See [REACTIVE_PROCEDURES.md](REACTIVE_PROCEDURES.md#on-aws-lambda).
- A **durable long-running run** is one run that is paused and resumed over a long time. Choose it when the thing that waits is one specific step in the middle of one specific task.

## How they combine

| Combination | Example |
| --- | --- |
| Short runs on a local machine | `tactus run --no-sandbox --session` behind cron and a mail filter |
| Short runs on AgentCore | `tactus agentcore deploy --short-run-session`, ticks from EventBridge Scheduler |
| Short runs on plain Lambda | SQS FIFO into `tactus.session.lambda_handler.handler`, DynamoDB for memory |
| Short runs with a durable event | The agent's handler calls `Human.approve`; that one run pauses and resumes while other events queue behind it |
| A reactive procedure on a durable function (demonstration only) | One long-lived function that sleeps between events, for weeks to months |

## A decision path

1. Does anything react to events over time? If no, you want a plain procedure: run it with `tactus run` or invoke it on a host.
2. If yes, can a run be short? Almost always. Build it from short runs, give it a session, and move to step 4.
3. If you want a process that stays up and exposes inspectable rules, use a reactive procedure.
4. Pick the host. On AWS, start with AgentCore. Use plain Lambda when the work is a quick handler wired to native triggers.
5. Does one step need to pause for days? Add `Human.*`, `Procedure.defer` or `Procedure.await_children` in the procedure, and on AWS use a durable function or AgentCore's resume.
