# Upgrading

Changes that can break a procedure that worked before, newest first. Each entry says what changed, how to tell if it affects you, and what to do.

## The Docker sandbox container has no network by default

**Before:** the container ran on Docker's default bridge network. It could reach the internet, your local network, services on the host through `host.docker.internal`, and other containers.

**Now:** `sandbox.network_mode` defaults to `broker_only`. The container runs with `--network none` and talks to the host broker over standard input and output, so model calls and brokered tools work as before. `broker_transport` is treated as `stdio` in this mode, and `tls` is refused. No `host.docker.internal` alias is added.

**Are you affected?** Yes, if code inside the container needs the network itself, such as a procedure that fetches web pages or calls an HTTP API from the container, or a setup that relies on `broker_transport: tcp` or `tls`.

**What to do.** Set the operator-only setting `sandbox.network_mode: bridge` in `~/.tactus/config.yml` (or pass `--sandbox-network bridge`). Each run then gets its own private Docker network, `tactus-sandbox-<execution id>`, with traffic between containers disabled, removed when the run ends. `host_declared` is accepted for future destination allow-lists and behaves like `bridge` for now. Procedure-supplied files cannot set it. See [SANDBOXING.md](SANDBOXING.md).

## Saved run files are signed

Checkpoint files and policy history files are signed with a key that lives outside the project, in `~/.tactus/integrity.key` (created with mode 0600 on first use; set `TACTUS_INTEGRITY_KEY_FILE` to use another file). A file that does not match its signature, for example a recorded answer edited by hand or a line deleted from a policy history, is refused with an error that names the file and `--accept-unverified-state`. That flag loads the file anyway and logs a warning.

Files written by an older version have no signature. They load with a warning and are signed the next time they are saved. A host with no writable home folder and no `TACTUS_INTEGRITY_KEY_FILE` (a Lambda function, an AgentCore runtime) runs without signing and logs one warning. Moving saved state to a machine with a different key makes it fail the check; copy the key file along with it.

## Programs and Python functions without a policy: a warning now, a denial later

**Before:** with a policy, a `cli.` or `plugin.` tool runs only if the operator's policy permits it. With no policy at all, nothing asked, so these tools ran.

**Now (this release warns):** a run with no policy still runs them, but logs one warning per run that lists the `cli.` and `plugin.` tools in use and says how to permit them. **A later release will deny them** unless an operator policy permits them, the same as runs that have a policy.

**Are you affected?** Yes, if a procedure declares `Tool { use = "cli.<program>" }` or `Tool { use = "plugin.<module>.<function>" }` and you run it without `--policy` or an operator policy in your configuration.

**What to do.** Write an operator policy that permits each tool by name (see [POLICY.md](POLICY.md#programs-and-python-functions-need-the-operators-permit)). To get the future behavior today, run with `--require-command-permit`, set `procedure_access.require_command_permit: true` in `~/.tactus/config.yml`, or set `TACTUS_REQUIRE_COMMAND_PERMIT=1`. Runs that already have a policy behave exactly as before.

## The Docker sandbox broker listens on loopback or the docker bridge, and decides policy

`sandbox.broker_bind_host` used to default to `0.0.0.0`. It now defaults to `127.0.0.1` on macOS and Windows and to the docker bridge gateway on Linux. If you set it yourself, nothing changes. If your containers reach the broker through another address, set `sandbox.broker_bind_host` to it. Code that spoke to the broker directly now needs a policy ticket for model, tool and MCP calls when the host decides policy (see [SANDBOXING.md](SANDBOXING.md)); the bundled runtime does this for you.
## Declared inputs and outputs are enforced

**Before:** `tactus run --param` accepted any text for any field (a bad enum, `count=abc` for an integer, an unknown name), an output that did not match `output` printed an error and the run still exited 0 with "completed successfully", direct tool calls skipped the tool's `input` check, and `Mocks { tool = { returns = ... } }` was ignored for direct calls to a Lua tool.

**Now:** all of these fail with a message that names the field, and the exit code is non-zero. See [CONTRACTS.md](CONTRACTS.md).

**Are you affected?** Yes, if a script passes `--param` values that do not fit the declared type or names that are not declared, if a procedure returns a value that does not match its `output` (for example `done.last_result()` is a table, not a string: use `.reason`), or if a procedure called a tool with arguments of the wrong type.

**What to do.** Fix the value, the declaration or the procedure. Output fields you do not want checked can be left out of `output`.

## File and environment access are closed by default

Two changes arrive together. Both apply to procedure code (the Lua in a `.tac` file) when it runs **without** the Docker sandbox. Inside the sandbox nothing changes in practice, because the container already limited both.

### 1. `File` reads and writes only inside the procedure's folder

**Before:** `File.read`, `File.write`, `File.exists` and `File.size` accepted any absolute path, and resolved a relative path against the folder you started the run from.

**Now:** they work only on files inside the folder that holds the `.tac` file, and a relative path is resolved against that folder. This is what `tactus.io` already did. Anything else is refused with an error that names the setting below.

**Are you affected?** Yes, if a procedure:

- passes an absolute path to `File`, such as `File.read("/data/input.csv")`;
- or uses a relative path and you run it from another folder, such as `tactus run procedures/report.tac` from the project root with `File.read("data/input.csv")` meaning `./data/input.csv`.

**What to do.** Either move the files under the procedure's folder, or have the operator allow the other folder. The operator is whoever runs the procedure; these settings cannot be set from a `.tac` file or from configuration that ships with one.

| Where | How |
| --- | --- |
| One run | `tactus run report.tac --no-sandbox --allow-files /data --allow-files .` |
| Every run on this machine | In `~/.tactus/config.yml`: `procedure_access:` with a list under `file_directories:` |
| A host you deploy (Lambda, AgentCore, a container) | The environment variable `TACTUS_ALLOW_FILE_DIRECTORIES`, with folders separated by `:` (`;` on Windows) |
| Your own application | `TactusRuntime(..., allowed_file_directories=["/data"])` |

```yaml
# ~/.tactus/config.yml
procedure_access:
  file_directories:
    - /data
    - ~/shared/reports
```

With a folder allowed, `File` reaches files in it by absolute path. A relative path still means the procedure's folder. To keep the old meaning of relative paths for a procedure run from the project root, allow the project root and write the absolute path, or run the procedure from its own folder.

The error you will see if you are affected:

```
File access refused: /data/input.csv is outside the procedure's folder. Procedure code reads and
writes files only inside the procedure's folder. To allow another folder, the operator names it
with `tactus run --allow-files <folder>`, ...
```

### 2. `os.getenv` returns only variables the operator allows

**Before:** `os.getenv("ANY_NAME")` returned the value of any environment variable, including model provider keys.

**Now:** it returns `nil` unless the operator has allowed that variable, and Tactus logs one warning per variable that names the setting. `TACTUS_MOCK_MODE` is always readable.

**Are you affected?** Yes, if a procedure calls `os.getenv` for anything other than `TACTUS_MOCK_MODE`. Search your procedures for `os.getenv`. Model provider keys are not affected: agents and models get their keys from the runtime, not from procedure code.

**What to do.** Allow the variables the procedure needs, by name:

| Where | How |
| --- | --- |
| One run | `tactus run report.tac --no-sandbox --allow-env SERVICE_REGION --allow-env STAGE` |
| Every run on this machine | In `~/.tactus/config.yml`: `procedure_access:` with a list under `environment_variables:` |
| A host you deploy | The environment variable `TACTUS_ALLOW_ENVIRONMENT_VARIABLES`, with names separated by commas |
| Your own application | `TactusRuntime(..., allowed_environment_variables=["SERVICE_REGION"])` |

```yaml
# ~/.tactus/config.yml
procedure_access:
  environment_variables:
    - SERVICE_REGION
    - STAGE
```

A better fix, where you can, is to pass the value as a procedure input and stop reading the environment.

Reading a variable is now also a policy action, `Tactus::Action::"env.read"`, with the variable's name in `context.input.name`. A variable must be allowed by the operator setting *and* by every policy layer.

### 3. Files that belong to the runtime are refused

Procedure code can no longer read or write, through `File` or `tactus.io`:

- anything in a `.tactus` or `.tac` folder (configuration and saved state);
- the operator's policy file given with `--policy` or `operator_policy_file`;
- the run's saved state file, its traces and any `*.policy-events.jsonl` file.

**Are you affected?** Only if a procedure read or wrote those files on purpose. There is no setting to allow it.

### 4. Policy rules on file paths

A file rule now sees the resolved path, named relative to the procedure's folder when the file is inside it (see [POLICY.md](POLICY.md#procedure-code)). A rule that matched an absolute path into the project, such as `like "/home/me/project/*"`, now sees the relative form and needs rewriting.

### Why

Most procedures run without the container. Before this change, any procedure, including one written by a model or downloaded from someone else, could read every file and secret its operator could. See the [trust model](TRUST_MODEL.md).

## Host objects handed to procedures need an allow-list

This arrived in 0.54.0 with the Lua sandbox fix, so it applies to any upgrade from 0.53 or earlier. It affects host applications that embed Tactus, not `.tac` files.

**Before:** an object your application handed to procedure code, for example with `lua_sandbox.inject_primitive("papyrus", papyrus_api)` or as the return value of a host function, was readable from Lua by any attribute name.

**Now:** procedure code reads an object only through the attribute names its class lists. An object whose class lists no names is opaque: Lua can hold it and pass it back to Python, but every read fails. Dicts, lists, dataclasses and Pydantic models are not affected; they arrive in Lua as plain tables.

**Are you affected?** Yes, if your application gives procedures its own Python objects and Lua code reads attributes or calls methods on them. The error you will see:

```
Sandbox: procedure code cannot read 'search' on a PapyrusApi object
```

**What to do.** List the names procedure code may read on the class:

```python
class PapyrusApi:
    lua_readable_attribute_names = frozenset({"search", "fetch"})
```

For a namespace object that resolves names dynamically, such as one that implements `__getattr__`, allow every public name instead:

```python
from tactus.core.lua_object_boundary import EveryPublicAttributeName

class PapyrusNamespace:
    lua_readable_attribute_names = EveryPublicAttributeName()
```

Names that start with `_` are never readable. See [SANDBOXING.md](SANDBOXING.md) for the full rules.
