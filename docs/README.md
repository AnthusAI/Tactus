# Tactus Docs Index

This folder contains design notes, guides, and reference docs for Tactus.

If you are new, start with the quick references and runnable examples first.

## For users (most common)

- `README.md` (repo root): overview + entry points
- `SPECIFICATION.md`: the language reference (DSL spec)
- Model primitive:
  - `docs/model-primitive.md` (quick reference)
  - `docs/model-training-walkthrough.md` (hands-on: train/eval/run)
- Decisions:
  - `docs/DECISIONS.md` (decision models: calibrated yes/no, choice and score answers from Jev or OpenAI Decisions, with thresholds, mocks and policy)
- Agent primitive:
  - `docs/agent-primitive.md` (quick reference)
- Testing:
  - `docs/BDD_TESTING.md` (Gherkin specs, mock mode, deterministic CI)
- Input and output contracts:
  - `docs/CONTRACTS.md` (what `--param` accepts, what a failed contract looks like, tool input checks, tool mocks)
- Checking your work:
  - `docs/VALIDATE.md` (`tactus validate`: what it catches, with an example of each error)
  - `docs/DOCTOR.md` (`tactus doctor`: install, extras, Docker, keys, storage)
- Tools:
  - `docs/TOOLS.md` (tooling + MCP integration)
- Deciding whether and how to use Tactus:
  - `docs/WHEN_TO_USE_TACTUS.md` (what Tactus is good at, when another tool is a better fit)
  - `docs/UPGRADING.md` (changes that can break a working procedure, and what to do about each)
  - `docs/TRUST_MODEL.md` (who is trusted, what procedure code can reach with and without Docker, what each layer promises)
  - `docs/THREAT_MODEL.md` (threats, controls, the risk register and the red-team exercise list)
- Durable runs:
  - `docs/RESUMING_RUNS.md` (run ids, `tactus runs`, `tactus resume`, `--fresh`, traces, and the replay rule)
- Policy:
  - `docs/POLICY.md` (Dogwood policy on every agent-caused action, author and operator layers)
  - `docs/POLICY_VOCABULARY.md` (design note: the names policies are written against)
- Reactive agents and where to run them:
  - `docs/CHOOSING_A_HOST.md` (host, durability and reactive agents are separate choices; start here)
  - `docs/REACTIVE_AGENTS.md` (reactive agents built from short runs that share a session: local, plain Lambda, AgentCore)
  - `docs/REACTIVE_PROCEDURES.md` (the always-on option: one process that runs `On.event` rules, with timers and an outbox)
- Durability:
  - `docs/DURABILITY.md` (checkpoint/replay design; includes historical snippets, but links to canonical patterns)
  - `docs/AGENTCORE.md` (the supported AWS host. Running a procedure on Amazon Bedrock AgentCore: portability, policy layers, deploy for Arm64 and x86_64, resume payloads, storage specification, cost guide)
  - `docs/DURABLE_LAMBDA.md` (for a single run that pauses for days: running a procedure as an AWS Lambda durable function: usage, quotas, deploy, approve, teardown)
  - `docs/MODEL_ATTEMPT_AUTHORITY.md` (host authorization and durable replay for physical model attempts)
- Configuration:
  - `docs/CONFIGURATION.md` (config cascade, sandbox config, registry env vars)

## For AI assistants / automated tooling

- `llms.txt` (repo root): canonical patterns and "do/don't" guidance
- `docs/model-primitive.md`: canonical Model syntax + registry + mocking patterns
- `docs/agent-primitive.md`: canonical Agent mental model + mocking patterns
- `docs/DECISIONS.md`: canonical Decision syntax, thresholds, mocks and policy
- `agent-skills/writing-tactus/`: an agent skill (SKILL.md plus a tested example) that teaches a coding agent to write, check and test Tactus procedures

## For contributors / implementers

- `docs/IMPLEMENTATION.md`: architecture and current status
- `docs/SANDBOXING.md`: threat model and sandbox design
- `docs/MODEL_PRIMITIVE_STATUS.md`: implementation status and milestones
- `docs/MODEL_PRIMITIVE_PLAN.md`: roadmap notes (contains historical sketches; canonical syntax lives elsewhere)
