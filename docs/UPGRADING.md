# Upgrading

Changes that can break a procedure that worked before, newest first. Each entry says what changed, how to tell if it affects you, and what to do.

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
