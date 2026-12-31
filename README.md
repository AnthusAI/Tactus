# Tactus

![Continuous integration][continuous-integration-badge]
![Coverage][coverage-badge]
[![PyPI release][pypi-badge]][pypi-link]
[![License][license-badge]][license-link]
[![Documentation][documentation-badge]][documentation-link]

**A language for agents that act on their own, with rules you can read.**

<!-- DRAFT first screen: proposed wording for Ryan's review (tcts-first-screen). -->

An agent that sends email, issues refunds or changes records needs more than a prompt telling it to be careful. In Tactus you write the agent, its tools and the rules it must obey in one small file. The runtime checks every action against those rules before it happens, pauses for a person when the rules say to, and picks up exactly where it left off after a crash.

```lua
Policy([[
permit (principal, action, resource);

forbid (principal, action == Tactus::Action::"send_email", resource)
unless temporal {
  formerly within 1h Tactus::Action::"human.approve"::response{ output.approved: true }
};
]])
```

A person who never wrote the procedure can add a second rule file when they run it, and an action must pass both. [Policy](docs/POLICY.md) is written in [Dogwood](https://github.com/dogwood-policy/dogwood) and enforced by the Tactus runtime, with or without a container.

> **Status:** Production. Tactus has been running production workloads for over a year. The [threat model](docs/THREAT_MODEL.md#risk-register) lists the risks that are still open.

## Try it in two minutes, with no API key

```bash
pip install tactus
```

**Step 1: run a procedure with no agent in it.** Save this as `nokey.tac`:

```lua
Procedure {
  input = { name = field.string{default = "World"} },
  output = { greeting = field.string{required = true} },
  function(input)
    return { greeting = "Hello, " .. input.name .. "!" }
  end
}
```

```bash
tactus run nokey.tac --no-sandbox --param name=Ada
```

**Step 2: add an agent and test it with a mocked model.** Save this as `hello.tac`:

```lua
local done = require("tactus.tools.done")

greeter = Agent {
  provider = "openai",
  model = "gpt-6-luna",
  system_prompt = "Greet the user by name: {input.name}. When done, call the done tool.",
  tools = {done}
}

Procedure {
  input = { name = field.string{default = "World"} },
  output = { greeting = field.string{required = true} },
  function(input)
    repeat
      greeter()
    until done.called()
    return { greeting = done.last_call().args.reason }
  end
}

Specification([[
Feature: Greeting
  Scenario: Agent greets and completes
    Given the agent "greeter" calls tool "done" with args {"reason": "Hello, World!"}
    When the procedure runs
    Then the done tool should be called exactly 1 time
    And the procedure should complete successfully
]])
```

```bash
tactus validate hello.tac     # check the file
tactus test hello.tac --mock  # run its specification; no model is called
```

**Step 3: run it with a real model.**

```bash
export OPENAI_API_KEY=your-key
tactus run hello.tac --no-sandbox
```

`tactus run` uses a Docker container by default and stops if Docker is not available. `--no-sandbox` runs the procedure directly on your machine, where it can read your files and environment variables. Read [what each choice protects](docs/TRUST_MODEL.md) before you run a procedure you did not write. If something does not work, `tactus doctor` checks your install ([docs/DOCTOR.md](docs/DOCTOR.md)).

Tactus needs Python 3.10 to 3.13. The base install is large (about 100 packages); [when Tactus is the right tool](docs/WHEN_TO_USE_TACTUS.md) lists what else to weigh.

## What you get

- **One readable file per agent.** Tools, agents, orchestration, policy and tests together, small enough to review in a diff.
- **Policy on every action.** Tool calls, model calls, sub-procedures and human steps are decided by rules before they run. Rules can depend on what already happened in the run. See [docs/POLICY.md](docs/POLICY.md).
- **Bounded autonomy.** Ordinary code for the steps that must be exact, agent turns for the steps that need judgment, and tools that you can change turn by turn.
- **Human approval that can wait for days.** `Human.approve` suspends the run and resumes on the same line. See [docs/DURABILITY.md](docs/DURABILITY.md) and [docs/RESUMING_RUNS.md](docs/RESUMING_RUNS.md).
- **Tests for behavior.** Gherkin specifications run against mocks in CI and against real models to measure how often a procedure does the right thing. See [docs/BDD_TESTING.md](docs/BDD_TESTING.md).
- **Calibrated checks before actions.** A `Decision` asks a decision model a closed question and returns a probability that a policy rule can require. See [docs/DECISIONS.md](docs/DECISIONS.md).
- **Runs where you do.** Locally, on AWS Lambda or on Amazon Bedrock AgentCore. See [docs/CHOOSING_A_HOST.md](docs/CHOOSING_A_HOST.md).
- **Models through LiteLLM.** OpenAI and Bedrock are the most exercised. See [docs/CONFIGURATION.md](docs/CONFIGURATION.md).

## Where to go next

| You want to | Read |
| --- | --- |
| See the whole pitch and a tour of every feature | [docs/OVERVIEW.md](docs/OVERVIEW.md) |
| Decide whether Tactus fits your problem | [docs/WHEN_TO_USE_TACTUS.md](docs/WHEN_TO_USE_TACTUS.md) |
| Look up the language | [SPECIFICATION.md](SPECIFICATION.md) |
| Browse every guide | [docs/README.md](docs/README.md) |
| Read runnable programs | [examples/](examples/) |
| Understand what is and is not protected | [docs/TRUST_MODEL.md](docs/TRUST_MODEL.md), [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md) |
| Upgrade a working procedure | [docs/UPGRADING.md](docs/UPGRADING.md) |
| Let a coding agent write Tactus | [agent-skills/](agent-skills/) |

## Contributing and security

Bug reports, questions and pull requests are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) explains how to set up, what to run before you open a pull request, and what to expect from review. To report a vulnerability privately, follow [SECURITY.md](SECURITY.md) and do not open a public issue.

## License

MIT. See [LICENSE](LICENSE).

[continuous-integration-badge]: https://github.com/AnthusAI/Tactus/actions/workflows/release.yml/badge.svg?branch=main
[coverage-badge]: https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2FAnthusAI%2FTactus%2Fbadges%2Fcoverage_badge.json
[pypi-badge]: https://img.shields.io/pypi/v/tactus
[pypi-link]: https://pypi.org/project/tactus/
[license-badge]: https://img.shields.io/github/license/AnthusAI/Tactus
[license-link]: https://github.com/AnthusAI/Tactus/blob/main/LICENSE
[documentation-badge]: https://img.shields.io/badge/docs-GitHub%20Pages-blue
[documentation-link]: https://anthusai.github.io/Tactus/
