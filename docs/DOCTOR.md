# Checking your setup with `tactus doctor`

`tactus doctor` reports whether this machine is ready to run Tactus. It changes nothing and never prints a key's value.

```bash
tactus doctor
```

It reports five sections:

| Section | What it tells you |
| --- | --- |
| Install | The Tactus version, where it is installed, and the Python version. |
| Extras | Which optional packages are installed (AWS, AgentCore, CLI, docs) and the `pip install "tactus[...]"` command for each one that is missing. |
| Docker | Whether the Docker daemon is reachable and whether the sandbox image is built. Without Docker, run procedures with `--no-sandbox`. |
| Keys | Which provider key variables are set (OpenAI, Anthropic, Google, Gemini, Azure OpenAI, AWS), by name only. Procedures without agents need none. |
| Storage | The directory where runs are stored for the current working directory, and the project config file if there is one. |

A missing extra, Docker or key is a warning with a suggested fix. Doctor exits `1` only if one of its own checks fails to run.

Example (abridged):

```
Docker
  ! Docker daemon: Docker CLI not found in PATH
      Start Docker, or run procedures with --no-sandbox

Keys
  ! Provider credentials: no provider key variables are set
      export OPENAI_API_KEY=... (or another provider key), or put it in a .env file next to your procedure

0 problem(s), 2 warning(s)
```
