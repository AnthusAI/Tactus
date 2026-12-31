# Tactus Configuration Guide

This guide explains how Tactus loads and merges configuration from multiple sources.

## Configuration Cascade

Tactus uses a **cascading configuration system** where settings from multiple sources are merged together, with clear priority ordering.

### Priority Order (Highest to Lowest)

1. **CLI Arguments** - Command-line parameters (e.g., `--param key=value`)
2. **Sidecar Config** - `procedure.tac.yml` next to your `.tac` file *(procedure-supplied)*
3. **Environment Variables** - Recognised variables such as `OPENAI_API_KEY` and `TACTUS_SANDBOX_ENABLED`. They beat every configuration file except the sidecar
4. **Local Directory Config** - `.tactus/config.yml` in the procedure's directory *(procedure-supplied)*
5. **Parent Directory Configs** - `.tactus/config.yml` files walking up to the project root *(procedure-supplied)*
6. **Project Config** - `.tactus/config.yml` in the current working directory *(procedure-supplied)*
7. **User Config** - `~/.tactus/config.yml` (also supports XDG: `~/.config/tactus/config.yml`)
8. **System Config** - `/etc/tactus/config.yml` (and `/usr/local/etc/tactus/config.yml`)

### Operator and procedure-supplied sources

Operator sources are your user config, the system config, your environment and the command line. Procedure-supplied sources are files that travel with a procedure's folder: the sidecar, a `.tactus/config.yml` in the procedure's folder, a parent folder or the current folder, and a `.env` file beside the procedure. A downloaded folder can contain any of these, so Tactus treats them as untrusted.

From procedure-supplied sources Tactus accepts only model settings: `default_model`, `default_provider`, `default_params`, `default_toolsets`, `temperature`, `max_tokens`, `top_p`, and `toolsets` entries of type `lua`, `filtered`, `combined`, `mcp` (a reference to a server you configured) or `builtin`. Everything else (`sandbox`, `mcp_servers`, `tool_paths`, `plugin` toolsets, provider keys, base URLs, `lua_sandbox`, `operator_policy`, `procedure_access`) is ignored. Tactus prints one warning before the run lists the ignored settings and how to opt in.

To accept everything from these files for one run, pass `--trust-procedure-config`. To do so on every run, set this in your user or system config (it is ignored anywhere else):

```yaml
procedure_access:
  trust_procedure_config: true
```

The search for parent configs starts in the procedure's folder and goes up only as far as the first folder containing `.git` or `pyproject.toml`. Without such a marker only the procedure's own folder is searched, so the walk never continues toward the filesystem root. The current folder's `.tactus/config.yml` is read as the project config.

Only a small set of model settings from the project config is exported as environment variables (`default_model`, `default_provider`, `temperature`, `max_tokens`, `top_p`). Your user and system configs are still exported in full. Put provider keys and base URLs in your user config or environment, not in a project folder.

### How Merging Works

- **Simple values** (strings, numbers, booleans): Higher priority overwrites lower priority
- **Lists**: Extended (combined) - items from all levels are included
- **Dictionaries**: Deep merged - nested keys are combined

**Exception: `operator_policy`.** The operator's Dogwood policy file is read only from user and system configuration (and from `tactus run --policy`). It is ignored, with a warning, in sidecar, directory and project configuration, because those files can ship with a procedure. See [POLICY.md](POLICY.md#operator-policy).

**Exception: `procedure_access`.** The folders and environment variables that procedure code may reach (`procedure_access.file_directories` and `procedure_access.environment_variables`) are read only from user and system configuration, for the same reason. In sidecar, directory and project configuration they are ignored. See [UPGRADING.md](UPGRADING.md) and the [trust model](TRUST_MODEL.md#what-the-operator-can-widen).

## Configuration Files

### User Configuration (`~/.tactus/config.yml`)

Use a user-wide config if you want to install Tactus once and run it from any directory.

**Location**: `~/.tactus/config.yml` (also supports XDG: `~/.config/tactus/config.yml`)

**Example**:
```yaml
# API Keys (sensitive - keep private)
openai_api_key: "sk-..."

# Operator Dogwood policy applied to every procedure you run (relative to this file)
operator_policy: policies/operator.dw
```

### Project Configuration (`.tactus/config.yml`)

The project configuration file contains settings scoped to a repository/directory tree.

**Location**: `.tactus/config.yml` in your project root

**Example**:
```yaml
# API Keys (sensitive - keep in .gitignore)
openai_api_key: "sk-..."

# AWS Credentials
aws:
  access_key_id: "..."
  secret_access_key: "..."
  default_region: "us-east-1"

# Common tool paths (shared across all procedures)
tool_paths:
  - "./common_tools"
```

**Security**: This file often contains secrets. Add it to `.gitignore`:
```
.tactus/config.yml
```

### Sidecar Configuration (`procedure.tac.yml`)

Sidecar configs contain **procedure-specific settings** that sit next to your `.tac` file.

**Naming Convention**:
- Preferred: `{procedure}.tac.yml` (e.g., `mortgage.tac.yml` for `mortgage.tac`)
- Alternative: `{procedure}.yml` (e.g., `mortgage.yml`)

**Example** (`examples/mortgage.tac.yml`):
```yaml
# Procedure-specific configuration
# This file is NOT sandboxed - keep it trusted!

# Additional tool paths for this procedure
tool_paths:
  - "./examples/tools"

# Override model for this specific procedure
default_model: "gpt-6-luna"

# Optional: procedure-specific MCP servers
# mcp_servers:
#   custom:
#     command: "node"
#     args: ["./custom-server.js"]
```

**Security**: Sidecar files are procedure-supplied, so by default only model settings in them take effect (see above). Keys such as `tool_paths`, `mcp_servers` and `sandbox` are ignored with a warning unless you run with `--trust-procedure-config`. Put them in your user config instead.

---

## Agent retry configuration (built-in)

Agents can opt into **built-in retries** for a single agent turn (one LLM call + tool execution + optional output validation).

This is configured **in the agent declaration** (inside your `.tac` file), not via global YAML.

### Recommended: `retry = { ... }`

In an `Agent { ... }` block you can add:

```lua
agent = Agent {
  name = "agent",
  model = "openai/gpt-6-luna",
  system_prompt = "…",
  retry = {
    enabled = true,
    attempts = 3,                    -- total attempts (first try + 2 retries)
    delay_seconds = 0.5,             -- base delay between attempts
    backoff = "exponential",         -- "constant" | "exponential"
    max_delay_seconds = 0,           -- optional cap (0 = no cap)
    jitter = false,                  -- optional randomize delay
    on = "infra_plus_validation",    -- "infra_only" | "validation_only" | "infra_plus_validation"
  },
}
```

Notes:
- Retries truncate the agent’s message history back to the start of the attempted turn.
- Authentication/configuration failures (e.g. missing API key) are not helped by retry and fail fast.

### Which retry layer should you use?

Tactus now has **three different retry shapes**, and they solve different problems:

- **Standard-library retry** (`max_retries` on helpers like classification/extraction): use this when a specific helper is enforcing a narrow output contract such as "must be one of these labels."
- **Agent retry** (`retry = { ... }` on `Agent { ... }`): use this when you want to retry a **single agent turn** because the provider failed or the agent returned an invalid structured payload.
- **Procedure loop** (`max_turns`, `max_attempts`, or your own Lua loop): use this when the workflow itself needs another step, another draft, more user input, or a deterministic quality/fixup pass.

Rule of thumb:

- If the same agent call should simply be tried again, use **Agent retry**.
- If the model needs **new feedback or new control flow**, use a **procedure loop**.
- If you are using a higher-level stdlib helper that already owns the prompt/validation loop, prefer its built-in **`max_retries`**.

### Legacy: `response = { retries = ..., retry_delay = ... }`

Older procedures may use:

```lua
response = { retries = 1, retry_delay = 0.25 }
```

This remains supported. If both `retry` and `response` are present, `retry` takes precedence.

## Lua Sandbox Limits

Procedure code always runs in the Lua sandbox. These optional limits apply to it whether or not the Docker sandbox is used:

```yaml
lua_sandbox:
  memory_limit_mb: 256        # memory allocated by Lua code; unset means no limit
  time_budget_seconds: 30     # time spent running Lua instructions; unset means no limit
```

Time spent waiting on models, tools, humans or other Python calls is not charged to the time budget. See [Sandboxing: Resource limits](./SANDBOXING.md#resource-limits) for what each limit covers.

`tactus run` reads these from the configuration cascade, and the IDE passes its merged configuration. When embedding, pass them in `TactusRuntime(external_config={"lua_sandbox": {...}})`. In Docker sandbox runs the host forwards them into the container, where they apply alongside the container's memory, CPU and timeout limits. Because `lua_sandbox` is not an accepted procedure-supplied setting, a sidecar cannot change these limits unless you run with `--trust-procedure-config`.

## Sandbox Configuration

Tactus runs procedures in Docker containers by default for security isolation. Sandbox settings are read only from operator sources (user config, system config, environment and command-line flags). A `sandbox:` section in a sidecar or project config is ignored unless you pass `--trust-procedure-config`.

Operator-only sandbox settings:

- `sandbox.allow_dangerous_mounts: true` permits volumes that expose the Docker socket, `/`, your home directory or system and credential folders (`/etc`, `/var`, `/usr`, `~/.ssh`, `~/.aws`, `~/.config`, ...). They are refused by default and every mount is logged at run start.
- `sandbox.env_allow: [NAME, ...]` adds names to the short list of environment variables allowed into the container (locale, `TZ`, `PYTHON*`, Tactus logging settings). Everything else, including provider keys and tokens, is dropped. A name that looks like a credential (it contains `KEY`, `SECRET`, `TOKEN`, `PASSWORD`, `CREDENTIAL` or `AUTH` as a word) is refused outright if you list it in `env_allow`: the run stops and explains that credentials belong at the gateway, where the broker adds provider keys on the host side.
- `sandbox.dev_mode: true` (or `TACTUS_SANDBOX_DEV_MODE=1`) mounts the live Tactus package and the `src` directory of a Biblicus checkout read-only. It is off by default, even for editable installs, and a warning lists the mounted host paths.

### Per-run spending cap

An operator can cap what one run spends on models. The cap counts tokens and dollars across every agent in the run, including sub-procedures, and refuses the next model call once a limit is reached (the call in progress finishes, so a run can overshoot by one call). Procedures and their sidecar files cannot set or raise it.

- `tactus run --max-run-tokens 200000 --max-run-cost 1.50`
- `TACTUS_MAX_RUN_TOKENS` and `TACTUS_MAX_RUN_COST_USD` environment variables
- In `~/.tactus/config.yml`: `run_budget: {max_tokens: 200000, max_cost_usd: 1.5}`

The command line wins over the environment, which wins over configuration files. In the sandbox the host resolves the limits and passes them to the container. Cost comes from the provider's price table, so a model with no known price counts tokens only.

### Basic Sandbox Settings

```yaml
# ~/.tactus/config.yml or .tactus/config.yml
sandbox:
  enabled: true                    # Default (CLI): require Docker sandbox
  image: "tactus-sandbox:local"    # Docker image name (auto-built on first use)
  timeout: 3600                    # Max execution time in seconds (default: 1 hour)
  mcp_servers_path: "~/.tactus/mcp-servers"  # Path to MCP servers
```

**Note**: If Docker is unavailable and `enabled: true`, execution will fail with an error. Use `--no-sandbox` or set `enabled: false` to explicitly run without isolation.

**Mock mode note**: `tactus test --mock` does not start MCP servers. If your `.tac` file declares `Toolset "x" { use = "mcp.<server>" }`, Tactus will create an empty placeholder toolset so mocked agent turns can run in CI. Real tool execution still requires `mcp_servers` configuration.

### Sandbox Image Build Modes

Tactus auto-builds the sandbox image the first time you run a procedure with Docker:

- **Source tree available**: the image bakes in the local Tactus source.
- **PyPI install only**: the image installs the same published Tactus version from PyPI.

This means `pip install tactus` plus `Tactus-examples` works without needing a full Tactus repo checkout.

### Resource Limits

Control memory and CPU usage per container:

```yaml
sandbox:
  limits:
    memory: "2g"     # Per-container memory limit (default: 2GB)
    cpus: "2"        # Per-container CPU cores (default: 2)
```

**Error handling**:
- Out of memory: Container killed with exit code 137
- Timeout exceeded: Container killed with exit code 124

### Network Configuration

Control network access for procedures:

```yaml
sandbox:
  network_mode: "broker_only"  # broker_only (default), bridge, or host_declared (operator-only)
  network: "bridge"            # Used only when network_mode is bridge or host_declared

  # Options for network:
  # - "bridge": A private per-run Docker network (allows outbound connections)
  # - "none": No network access in the runtime container (most secure)
  # - "host": Use host network (not recommended for security)
  # - "custom-network": Use a custom Docker network
```

The default `network_mode: broker_only` gives the container no network. With the brokered sandbox runtime this can still support LLM calls because the runtime talks to a host-side broker over the configured broker transport (default: `stdio`).

If you enable runtime networking (`network != none`), treat that as higher risk and enforce egress controls so the runtime can only reach the broker. See [Sandboxing Guide: Threat Model](./SANDBOXING.md#threat-model).

### Broker Transport

Control how the secretless runtime container communicates with the host broker:

```yaml
sandbox:
  broker_transport: "stdio"  # default (works with network: none)
```

Options:
- `stdio`: Local Docker MVP; container stays networkless and communicates via the docker attach stdio channel
- `tcp`: Remote-style connectivity; requires `sandbox.network != none`
- `tls`: Same as `tcp` but wrapped in TLS; requires `sandbox.network != none`

### Volume Mounts

**Default behavior**: Tactus automatically mounts your current directory to `/workspace:rw`, making it easy for procedures to read and write project files. This is safe because:
- Container isolation prevents access outside the mounted directory
- Git provides version control and rollback capability
- You can review all changes before committing

To disable the default mount:

```yaml
sandbox:
  mount_current_dir: false  # Disable automatic current directory mount
```

**Additional volume mounts**: Mount other host directories into the container:

```yaml
sandbox:
  volumes:
    - "/host/data:/data:ro"           # Read-only mount
    - "/host/outputs:/outputs:rw"     # Read-write mount
    - "../other-repo:/external:ro"    # Relative paths supported
```

**Path resolution**:
- Relative paths (e.g., `./data`, `../repo`) resolve from the procedure directory
- `~` expands to your home directory
- Absolute paths used as-is

**Volume modes**:
- `:ro` - Read-only (safer when you don't need writes)
- `:rw` - Read-write (default if not specified)

**Default mounts** (always included):
- Current directory: `.:/workspace:rw` (unless `mount_current_dir: false`)
- MCP Servers: `~/.tactus/mcp-servers` at `/mcp-servers` (read-only, if exists)

### Environment Variables

Pass environment variables to the container:

```yaml
sandbox:
  env:
    CUSTOM_VAR: "value"
    DEBUG: "true"
    LOG_LEVEL: "info"
```

Tactus intentionally blocks common secret env vars from entering the runtime container. For LLM calls, provide credentials to the host/broker side (for example via your shell environment or host-side config loading), not via `sandbox.env`.

---

## Model Registry Configuration (Training/Evaluation)

Training (`tactus train`) and registry-backed inference (`type = "registry"`) use a model registry.

By default, Tactus uses the **local filesystem registry** at:

- `~/.tactus/models`

### Environment Variables

These environment variables control which registry implementation is used and where it stores data:

- `TACTUS_REGISTRY_TYPE`
  - `local` (default)
  - `mlflow`
  - `sagemaker`
- `TACTUS_REGISTRY_DIR`
  - Local registry directory (used when `TACTUS_REGISTRY_TYPE=local`)
- `TACTUS_REGISTRY_TRACKING_URI`
  - MLflow tracking URI (used when `TACTUS_REGISTRY_TYPE=mlflow`)
- `AWS_REGION` / `AWS_DEFAULT_REGION`
  - Region for SageMaker (used when `TACTUS_REGISTRY_TYPE=sagemaker`)

### Recommended: isolate your registry for experiments

If you are training models while learning, it is often helpful to keep the registry in a disposable directory:

```bash
export TACTUS_REGISTRY_TYPE=local
export TACTUS_REGISTRY_DIR="$(mktemp -d)"
echo "Using registry dir: $TACTUS_REGISTRY_DIR"
```

This keeps your main registry (`~/.tactus/models`) clean.


### Per-Procedure Sandbox Configuration

Use sidecar files to customize sandbox settings per procedure:

**Example**: `financial_analysis.tac.yml`
```yaml
# Procedure-specific sandbox configuration
sandbox:
  enabled: true

  limits:
    memory: "4g"      # More memory for data-heavy processing
    cpus: "4"         # More CPU cores

  timeout: 1800       # 30 minute timeout

  network: "none"     # No network access for sensitive data

  volumes:
    - "/data/financial:/data:ro"      # Read-only financial data
    - "/output/reports:/reports:rw"   # Write reports here

  env:
    DATA_PATH: "/data"
    OUTPUT_PATH: "/reports"
```

**Use cases for per-procedure sandbox configs**:
- Higher resource limits for data-intensive procedures
- Network isolation for procedures handling sensitive data
- Custom volume mounts for specific data sources
- Procedure-specific environment variables

### Disabling the Sandbox

To run without Docker isolation:

**Via CLI**:
```bash
tactus run procedure.tac --no-sandbox
```

**Via configuration**:
```yaml
sandbox:
  enabled: false
```

**Security warning**: Running without sandbox removes OS-level isolation. Only disable for trusted procedures or development. See [Sandboxing Guide](./SANDBOXING.md) for security implications.

### Directory-Level Configuration

You can place `.tactus/config.yml` files in any directory to configure settings for procedures in that directory and subdirectories.

**Example structure**:
```
project/
  .tactus/
    config.yml          # Root config (API keys)
  examples/
    .tactus/
      config.yml        # Config for all examples
    mortgage.tac
    mortgage.tac.yml    # Sidecar for specific procedure
```

## Configuration Examples

### Example 1: Simple Sidecar

**File**: `examples/calculator.tac.yml`
```yaml
tool_paths:
  - "./examples/tools"
```

**Result**: Procedure uses tools from `./examples/tools` in addition to any tools from root config.

### Example 2: Override Model

**Root config** (`.tactus/config.yml`):
```yaml
default_model: "gpt-4o"
```

**Sidecar** (`quick_task.tac.yml`):
```yaml
default_model: "gpt-6-luna"
```

**Result**: This specific procedure uses `gpt-6-luna` instead of the default `gpt-4o`.

### Example 3: Extend Tool Paths

**Root config**:
```yaml
tool_paths:
  - "./common_tools"
```

**Directory config** (`examples/.tactus/config.yml`):
```yaml
tool_paths:
  - "./examples/shared_tools"
```

**Sidecar** (`examples/mortgage.tac.yml`):
```yaml
tool_paths:
  - "./examples/tools"
```

**Result**: Procedure has access to all three tool paths:
- `./common_tools` (from root)
- `./examples/shared_tools` (from directory)
- `./examples/tools` (from sidecar)

### Example 4: CLI Override

```bash
# Root config has default_model: "gpt-4o"
# Sidecar has default_model: "gpt-6-luna"

# CLI argument overrides everything:
tactus run procedure.tac --param model="gpt-3.5-turbo"
```

**Result**: Uses `gpt-3.5-turbo` (CLI takes precedence).

## Security Considerations

### Safe: `.tac` Files

`.tac` files contain **sandboxed Lua code** and are safe for:
- User contributions
- AI generation
- Sharing publicly

**Never put configuration in `.tac` files** - they should remain pure code.

### Trusted: Configuration Files

Configuration files (`.yml`) can contain:
- API keys
- File paths
- Command execution
- MCP server definitions

**Only use trusted configuration files** from sources you control.

### Recommended `.gitignore`

```
# Ignore root config (contains secrets)
.tactus/config.yml

# Optionally ignore sidecar configs if they contain secrets
*.tac.yml
```

## Environment Variables

### Dotenv files (`.env`)

The **Tactus CLI** loads `.env` and then `.env.local` if they exist (using [python-dotenv](https://github.com/theskumar/python-dotenv)):

1. **Current working directory** — loaded once at startup, before `load_tactus_config()` applies YAML-based config.
2. **Directory of the procedure file** — when you run `tactus run`, `validate`, `test`, or `eval` with a path to a procedure file, env files next to that file are loaded as well.

Variables already set in the process (including from your shell or an earlier `.env`) are **not** overridden.

Using the `tactus` package as a library without the CLI does not load these files; call `python-dotenv` yourself if you need the same behavior.

Tactus reads these environment variables as fallback configuration:

- `OPENAI_API_KEY` - OpenAI API key
- `GOOGLE_API_KEY` - Google Gemini API key
- `TYPESAFE_API_KEY` - Typesafe API key, for `Decision` blocks with `provider = "typesafe"` (config: `typesafe.api_key`)
- `TACTUS_TYPESAFE_KEY_SECRET_ID` - on AWS hosts, the name of a Secrets Manager secret holding the Typesafe key, read once per cold start into `TYPESAFE_API_KEY`
- `DEFAULT_DECISION_PROVIDER`, `DEFAULT_DECISION_MODEL` - provider and model for `Decision` blocks that name none (config: `default_decision_provider`, `default_decision_model`). See [DECISIONS.md](DECISIONS.md#configuration)
- `AWS_ACCESS_KEY_ID` - AWS access key
- `AWS_SECRET_ACCESS_KEY` - AWS secret key
- `AWS_DEFAULT_REGION` - AWS region
- `TOOL_PATHS` - JSON array of tool paths (e.g., `'["./tools"]'`)

Environment variables have the **lowest priority** and are overridden by any config file.

## Best Practices

### 1. Separate Secrets from Code

**Do**:
- Keep API keys in a Tactus config file (user-wide or project-specific)
- Add `.tactus/config.yml` to `.gitignore`
- Use environment variables in CI/CD

**Don't**:
- Put secrets in sidecar configs that are committed to git
- Put configuration in `.tac` files

### 2. Use Sidecar Configs for Procedure-Specific Settings

**Good use cases**:
- Tool paths specific to a procedure
- Model overrides for specific tasks
- Procedure-specific MCP servers

**Example**:
```yaml
# mortgage_calculator.tac.yml
tool_paths:
  - "./financial_tools"
default_model: "gpt-6-luna"  # Cheaper model for simple math
```

### 3. Use Directory Configs for Shared Settings

If multiple procedures in a directory share settings, use a directory-level config:

```
examples/
  .tactus/
    config.yml         # Shared by all examples
  mortgage.tac
  loan.tac
  investment.tac
```

### 4. Document Configuration Requirements

In your procedure comments, document what configuration is needed:

```lua
--[[
Mortgage Calculator

Configuration required:
- tool_paths: Must include "./financial_tools"
- openai_api_key: Required for LLM calls

See mortgage.tac.yml for example configuration.
]]--
```

## Troubleshooting

### Configuration Not Loading

**Check**:
1. File exists and has correct name (`.tac.yml` or `.yml`)
2. YAML syntax is valid (use a YAML validator)
3. File is in the correct location (same directory as `.tac` file)
4. Run with `--verbose` to see config loading messages

### Lists Not Extending

Lists are automatically extended (combined) from all config levels. If you see unexpected behavior:

1. Check for duplicate entries (duplicates are removed)
2. Verify the list key name is consistent across configs
3. Use `--verbose` to see the merged configuration

### Priority Not Working

Remember the priority order:
1. CLI args (highest)
2. Sidecar
3. Local directory
4. Parent directories
5. Root
6. Environment (lowest)

If a value isn't being used, check if it's being overridden by a higher-priority source.

## Advanced: Programmatic Usage

You can use the configuration manager directly in Python:

```python
from pathlib import Path
from tactus.core.config_manager import ConfigManager

# Load configuration cascade
config_manager = ConfigManager()
config = config_manager.load_cascade(Path("procedure.tac"))

# Access merged configuration
tool_paths = config.get("tool_paths", [])
api_key = config.get("openai_api_key")
```

## See Also

- [Sandboxing & Security](SANDBOXING.md) - Security concepts and threat models
- [Tool Roadmap](TOOL_ROADMAP.md) - Information about tool loading
- [README](../README.md) - General Tactus documentation
- [Examples](../examples/) - Example procedures with sidecar configs
