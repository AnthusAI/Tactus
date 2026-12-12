# Trust model

This page says who Tactus trusts, who it does not, and which layer stands between each of them and your machine. Read it before you run a procedure you did not write, before you give an agent a tool that changes things, and before you put Tactus in front of other people's data.

The short version:

- **The agent is not trusted.** A model can be wrong, and it can be talked into things by the text it reads. Tactus is built to constrain it.
- **The procedure file is trusted like any other program you run, unless you put it in the container.** The Lua sandbox keeps honest code inside the capabilities Tactus provides. It is not a wall against code written to break out.
- **The operator has the last word.** Whoever runs the procedure decides the configuration, the operator policy and whether a container is used. A procedure cannot override them.

If you remember one rule: **run a procedure you do not trust in the Docker sandbox, and never with `--no-sandbox`.**

## Who is involved

| Party | Who they are | Trusted? | What constrains them |
| --- | --- | --- | --- |
| **Operator** | The person or service that starts the run: you at a terminal, a host application, a Lambda function | Yes. The operator is the authority | Nothing in Tactus. The operator sets configuration, the `--policy` file and the sandbox |
| **Author** | Whoever wrote the `.tac` file. Often the operator; sometimes a colleague, a download or a model | Like any code you choose to run | The Lua sandbox, policy, and the container if the operator uses one |
| **Agent** | The model taking turns inside a procedure | No | The tools the procedure gives it, policy (author and operator layers), human approvals, iteration limits |
| **Content** | Web pages, documents, tool results and messages the agent reads | No. Treat it as hostile input to the agent | It can only act through the agent, so everything that constrains the agent constrains it |
| **Tools and MCP servers** | The functions, programs and servers a procedure calls | As much as you trust their code and their vendor | Policy decides whether a call happens. Nothing in Tactus inspects what an allowed tool does inside |
| **People answering** | Whoever approves, rejects or types an answer to a `Human` request | Yes, for the question asked | The channel that delivers the request. Tactus does not authenticate the person; the channel does |
| **Operator configuration** | `~/.tactus/config.yml`, system config, environment variables, command-line flags | Yes. They are operator-level | Nothing |
| **Procedure-supplied files** | A sidecar `.tac.yml`, a `.tactus/config.yml` in the procedure's folder, a parent folder or the current folder, a `.env` beside the procedure | No. They can ship in a download | Only model settings are accepted. Sandbox, MCP servers, tool paths, keys and base URLs are ignored unless the operator opts in |
| **Model provider** | The service that runs the model | With everything you send it | Your provider agreement. Prompts, tool results and file contents the agent sees leave your machine |

## The two questions

Most confusion about safety in Tactus comes from mixing up two different questions.

**"What can the agent do?"** The agent can do only what the procedure lets it do: call the tools it was given, with policy checking every call. This holds in every run, with or without Docker. It is the question Tactus answers best.

**"What can the procedure's own code do?"** This depends on how the procedure is run, and the answer without a container is "more than you might expect". The next section is exact about it.

## What procedure code can reach

Procedure code is the Lua in the `.tac` file: the `Procedure` function, inline tool functions and anything they `require`.

| Capability | Without Docker (`--no-sandbox`, embedding, IDE fallback) | In the Docker sandbox |
| --- | --- | --- |
| Lua `io`, the real `os`, `load`, `dofile`, the Python bridge | Removed | Removed |
| Read and write files **under the procedure's folder** with `File` and `tactus.io` | Yes | Yes, in the mounted workspace |
| Read and write files outside the procedure's folder with `File` | Only in folders the operator allows (`--allow-files`, see below) | Only inside the container and its mounts |
| Read or write the runtime's own files: `.tactus` and `.tac` folders, the operator's policy file, saved state and policy history | Refused | Refused |
| Absolute paths through `tactus.io.*` (CSV, JSON, Parquet and the rest) | Refused | Refused |
| `../` paths that leave the procedure's folder | Refused | Refused |
| Read environment variables with `os.getenv` | Only variables the operator allows (`--allow-env`, see below); others read as `nil` | Only allowed variables of the container's environment, which holds no provider keys |
| Network requests through standard library modules such as `tactus.web` | Yes, from the host | Yes, from the container unless `sandbox.network: none` |
| Run a host program (`Tool { use = "cli.<command>" }`) or a Python function (`Tool { use = "plugin.<module>.<function>" }`) | Yes, with the operator's rights | Inside the container |
| Call model providers | Yes, with keys from the host environment | Through the host-side broker; the container never holds the keys |
| Use unlimited memory and time | Yes, unless `lua_sandbox` limits are set | Bounded by the container's memory, CPU and timeout |

### What the operator can widen

Files and environment variables are closed by default and opened by the operator, never by the procedure:

| To allow | One run | Every run on this machine | A deployed host | Your own application |
| --- | --- | --- | --- | --- |
| A folder for `File` | `--allow-files <folder>` | `procedure_access.file_directories` in `~/.tactus/config.yml` | `TACTUS_ALLOW_FILE_DIRECTORIES` | `allowed_file_directories=[...]` |
| An environment variable | `--allow-env <NAME>` | `procedure_access.environment_variables` in `~/.tactus/config.yml` | `TACTUS_ALLOW_ENVIRONMENT_VARIABLES` | `allowed_environment_variables=[...]` |

### What a downloaded folder can and cannot configure

Files that travel with a procedure's folder are untrusted. By default they can set `default_model`, `default_provider`, `default_params`, `default_toolsets`, `temperature`, `max_tokens`, `top_p` and non-code toolset definitions. They cannot set `sandbox` (so they cannot turn the sandbox off, add volumes or pass environment variables), `mcp_servers`, `tool_paths`, plugin toolsets, provider keys, base URLs, `lua_sandbox` limits, `operator_policy` or `procedure_access`. Tactus ignores those keys and prints one warning before the run. The search for parent `.tactus/config.yml` files stops at the first folder with a `.git` or `pyproject.toml` and never walks toward `/`. A project `.tactus/config.yml` exports only model settings as environment variables.

The operator opts in with `tactus run --trust-procedure-config`, or `procedure_access.trust_procedure_config: true` in user or system configuration (it has no effect in any other file).

A `.env` file beside a procedure may still supply credentials, and Tactus prints a one-line notice naming the files it loaded. Any `TACTUS_` variable in it, and any variable ending in `_BASE_URL`, `_API_BASE` or `_ENDPOINT_URL`, is ignored with a warning; set those in your own environment.

Even operator configuration cannot mount the Docker socket, `/`, your home directory or system and credential folders unless `sandbox.allow_dangerous_mounts: true`. Containers receive only an allow-list of environment variables (extend with `sandbox.env_allow`). Development mode, which mounts live Tactus and Biblicus source, is off unless you enable it.

The settings in the table above are read only from places the procedure's author does not control. A sidecar file or a project `.tactus/config.yml` that names them is ignored. Allowed folders apply to `File`; `tactus.io` always stays inside the procedure's folder.

Versions up to 0.55 allowed both by default. If you are upgrading, read [UPGRADING.md](UPGRADING.md).

These defaults stop mistakes and stop a procedure from helping itself to your files and keys. They are enforced in the same process as the procedure, so they are not containment of code built to attack the runtime: a `cli.` or `plugin.` tool, for example, runs with your full rights. For procedures you do not trust, use the container.

## What each layer promises

| Layer | Present | Promises | Does not promise |
| --- | --- | --- | --- |
| **Lua sandbox** | Every run | Procedure code reaches the host only through Tactus primitives, standard library modules, host-registered modules and declared tools. Mistakes and model-written code stay inside those | Containment of hostile code. It runs in the same process as the runtime. The capabilities it allows (files, environment, network, tools) are powerful |
| **Policy (author and operator)** | Every run that has a policy | Every tool call, model call, sub-procedure, human step, file read or write, web search and host function is decided before it happens, and both layers must allow it. The operator's layer cannot be seen or changed by the procedure | Anything about what an allowed tool does inside. Protection from hostile procedure code without a container, because the check runs in the same process. Coverage of `os.getenv` |
| **Human approval** | Where the procedure asks, or policy requires it | The run stops until a person answers | That the person read the request carefully, or that the person is who you think. The channel decides that |
| **Docker sandbox and broker** | When the operator uses it (required by `tactus run` unless `--no-sandbox`) | The procedure runs in a throwaway container with only the workspace mounted. Provider keys stay on the host. Policy is decided on the host, outside the container | Network isolation by default (the default network is `bridge`). A hardened container: capabilities are not dropped and the root filesystem is writable. Protection of the files in the mounted workspace |
| **Sealed network** | `sandbox.network: none` | The container cannot reach the internet directly | Anything about what the host-side broker is asked to do on its behalf |
| **Per-invocation hosts** (Lambda, AgentCore) | When deployed that way | Each invocation starts clean, with the IAM permissions you gave it | Separation of tenants who share storage. You must scope storage per user or session yourself |

## Choosing how much to trust a procedure

| The procedure is... | Run it like this | Why |
| --- | --- | --- |
| Yours, or reviewed by you like any code | Any way you like. `--no-sandbox` is reasonable | It has your rights either way, as a Python script would |
| Written or edited by a model, and reviewed | Without Docker is acceptable. Add a `Policy` block or an operator policy for the actions that matter | The Lua sandbox and policy are designed for exactly this: honest code that may be wrong |
| Written by a model and **not** reviewed | Docker sandbox, with an operator policy | Mistakes can still read your files and environment without a container |
| From someone you do not know | Docker sandbox, `sandbox.network: none`, an operator policy, and no sidecar `.tac.yml` from the same source | Assume it is hostile. Only the container contains hostile code |
| Run for many users | A per-invocation host with storage scoped per user, plus an operator policy | The runtime does not separate tenants for you |

## Choosing how much to trust an agent

The agent is never trusted, so the question is how much damage a wrong or manipulated agent could do with what you gave it.

- **Give it the fewest tools that do the job**, and change the set as the procedure moves on. A tool the agent does not have cannot be misused.
- **Put the irreversible steps in procedure code behind `Human.approve`**, not in a tool the agent can call freely.
- **Write policy for limits that must hold no matter what the agent says**: amounts, counts, order ("no refund before a lookup"), and required approvals. The operator's policy is the place for limits the author should not be able to relax.
- **Assume the content it reads is trying to redirect it.** A web page or an email can contain instructions. Policy and tool selection still hold when the agent is fooled; the system prompt does not.
- **Remember what leaves the machine.** Everything in the agent's context goes to the model provider.

## Using policy to narrow access further

The defaults keep procedure code in its own folder. A policy can narrow that again, for procedure code and agents alike, for example to make a folder read-only:

```
@id("inputs_are_read_only")
forbid (principal, action == Tactus::Action::"file.write", resource)
when { context.input.path like "inputs/*" };

@id("only_the_region_variable")
forbid (principal, action == Tactus::Action::"env.read", resource)
unless { context.input.name == "SERVICE_REGION" };
```

Put rules like this in the operator's policy file (`tactus run --policy`), which procedure code cannot read or write.

This is a guardrail against mistakes, not containment. See [What procedure-code policy promises](POLICY.md#what-procedure-code-policy-promises).

## Where to read more

- [Threat model and risk register](THREAT_MODEL.md): what can go wrong, what stops it, and what is still open.
- [Sandboxing](SANDBOXING.md): how each layer is built and configured.
- [Policy](POLICY.md): how to write the rules.
- [When Tactus is the right tool, and when it is not](WHEN_TO_USE_TACTUS.md).
