# When Tactus is the right tool, and when it is not

Tactus is a language and runtime for agent programs that must run unattended and be trusted to: procedures that mix ordinary code with agent turns, pause for people, survive restarts, and stay inside rules you can read. This page helps you decide in a few minutes whether that is your problem.

## Use Tactus when

- **An agent takes real actions and a wrong one costs something.** Refunds, emails, tickets, deploys, changes to records. Tool control, policy and approvals are the reason Tactus exists.
- **A person must approve or answer partway through**, and may take hours or days. The run suspends at `Human.approve` and resumes at the same line.
- **The workflow is long or must survive failure.** Each agent turn, tool call and human answer is checkpointed, so a crash or a deploy does not repeat finished work.
- **Someone other than the author sets the limits.** An operator policy file constrains every procedure without editing it, and an agent cannot see or change it. Procedure code is refused the policy file too, but without the container that refusal is enforced in the same process as the procedure, so run procedures you did not write in the container (see [TRUST_MODEL.md](TRUST_MODEL.md)).
- **A check must pass before an action runs, and you want a number behind it.** A `Decision` asks a decision model a closed question and returns a calibrated probability; a policy rule can refuse the action unless that decision answered yes. See [DECISIONS.md](DECISIONS.md).
- **You want the whole agent in one reviewable file**: tools, agents, orchestration, policy and tests together, small enough for a person or a model to read and for a diff to mean something.
- **You need to test behavior, not just code.** Specifications run against mocks in CI and against real models to measure how often the procedure does the right thing.
- **Models write or edit your orchestration.** A small language with a restricted VM is a safer target for generated code than a Python codebase.

## Consider something else when

| Your situation | Why Tactus is a poor fit | Better fit |
| --- | --- | --- |
| **One model call, or a prompt chain with no tools and no state** | Nothing to checkpoint, constrain or approve. You would carry a runtime for a function call | The provider's SDK, or DSPy for prompt optimization |
| **A chat assistant where a person watches every turn** | The person is the guardrail. Durability and policy add little | An agent SDK or a chat framework |
| **Low-latency request paths** (tens of milliseconds, high request rates) | Starting the runtime takes several seconds (a hello world measured about 5 seconds on version 0.57.1) and each step is checkpointed. It is built for work that takes seconds to days | Direct model calls behind your own service |
| **Durable workflows with no model in them** | Tactus's durability is designed around agent turns and human pauses, with file storage and AWS hosts today | A general workflow engine such as Temporal or AWS Step Functions |
| **Your team will not adopt a second language** | Procedures are written in Lua. It is small, but it is not Python, and Python libraries are reached through tools, not imports | A Python-native framework such as LangGraph |
| **You need durable hosting outside AWS today, with no work on your side** | The built-in storage backends are memory and file, and the packaged durable hosts are AWS Lambda and Amazon Bedrock AgentCore. Elsewhere you supply storage and a host | A framework with a managed platform on your cloud, or plan to write a storage adapter |
| **You must run code from strangers, for many tenants, out of the box** | The Lua VM is not a containment boundary, the container is not sealed by default, and tenant separation is the embedding application's job. See the [trust model](TRUST_MODEL.md) | A platform built on per-tenant micro-VMs, with Tactus inside each if you want it |
| **Non-developers build the automations by drawing them** | Tactus is code. The IDE helps developers; it is not a visual builder | n8n, Zapier or a similar visual tool |
| **Free-form multi-agent collaboration is the goal** | Tactus favors explicit control flow: your code decides who acts next | A role-based framework such as CrewAI |
| **A small install matters** (edge devices, tight container limits) | The base install is about 100 packages and over 300 MB | A thin SDK |

## Costs to know before you commit

These are true of Tactus today. We would rather you hear them here.

- **Lua.** Most developers can read it in an afternoon, but your team's Python tooling, linters and habits do not carry over.
- **Replay rules.** After a restart, code between checkpoints runs again. It must be deterministic, and side effects belong in tools or `Step.checkpoint`. This is the same discipline every durable-execution system asks for.
- **Durability is something you turn on.** `tactus run` keeps checkpoints in memory unless you pass `--storage file`. See [DURABILITY.md](DURABILITY.md).
- **Safety depends on how you run it.** Without the Docker sandbox, a procedure can read your files and environment. Policy constrains agents everywhere; containing hostile code needs the container. See the [trust model](TRUST_MODEL.md).
- **Docker by default.** `tactus run` wants Docker unless you pass `--no-sandbox`.
- **Open risks exist and are listed.** The [threat model](THREAT_MODEL.md#risk-register) names what is not yet closed.

## How Tactus compares

| | Tactus | LangGraph | Temporal | Plain Python with an agent SDK |
| --- | --- | --- | --- | --- |
| **How you express the workflow** | Imperative code in a small language | A graph of nodes and edges in Python | Workflow and activity functions in a general language | Whatever you write |
| **Durability** | Checkpoints at agent turns, tool calls and human steps | Checkpoints at graph steps | Event-sourced replay of everything; the most mature option | You build it |
| **Human approval** | A primitive that suspends the run | Interrupts | Signals; you build the rest | You build it |
| **Rules an operator can impose** | Built in: two policy layers decided before every action | Not built in | Not built in | You build it |
| **Constraining generated code** | Restricted VM plus optional container | Runs as Python | Runs as your language | Runs as Python |
| **Ecosystem and hiring** | Small | Large | Large | Largest |
| **Best at** | Unattended agents that act, under rules | Python teams who want explicit agent graphs | Any long-running business process | Prototypes and simple agents |

None of these choices is permanent. A common path is to prototype in Python, then move the workflows that take real actions into Tactus when "it mostly works" stops being good enough.

## Still unsure?

Ask three questions:

1. **Does the agent change anything outside the conversation?** If no, you probably do not need Tactus.
2. **Would a wrong action, or a lost run, be an incident?** If yes, you need what Tactus provides, here or elsewhere.
3. **Can your team accept a second, small language to get it?** If yes, start with the [policy hello world](POLICY.md#hello-world). If no, a Python-native framework with your own guardrails is the honest answer.
