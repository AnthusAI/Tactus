"""
Sandbox configuration model for Docker-based isolation.

Defines the SandboxConfig Pydantic model for controlling container execution.
"""

import os
import re
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, Field, model_validator

CONTAINER_ENVIRONMENT_ALLOWED_NAMES = frozenset(
    {
        "LANG",
        "LANGUAGE",
        "TZ",
        "TERM",
        "NO_COLOR",
        "FORCE_COLOR",
        "COLORTERM",
        "PYTHONPATH",
        "TACTUS_MOCK_MODE",
        "TACTUS_LOG_LEVEL",
        "TACTUS_LOG_FORMAT",
        "TACTUS_TRACE_LLM_MESSAGES",
        "TACTUS_TRACE_CONTEXT",
        "AWS_REGION",
        "AWS_DEFAULT_REGION",
    }
)
CONTAINER_ENVIRONMENT_ALLOWED_PREFIXES = ("LC_", "PYTHON")

DANGEROUS_HOST_DIRECTORIES = (
    "/etc",
    "/var",
    "/usr",
    "/bin",
    "/sbin",
    "/lib",
    "/lib32",
    "/lib64",
    "/boot",
    "/dev",
    "/proc",
    "/sys",
    "/root",
    "/run",
    "/System",
    "/Library",
    "/private/etc",
    "/private/var",
)
DANGEROUS_HOST_DIRECTORY_EXCEPTIONS = (
    "/var/folders",
    "/var/tmp",
    "/private/var/folders",
    "/private/var/tmp",
)
DANGEROUS_HOME_ENTRIES = (
    ".ssh",
    ".aws",
    ".config",
    ".gnupg",
    ".kube",
    ".docker",
    ".azure",
    ".tactus",
    ".netrc",
    ".git-credentials",
    ".pypirc",
    ".npmrc",
)
DEFAULT_WORKSPACE_VOLUME = ".:/workspace:rw"
NETWORK_MODE_BROKER_ONLY = "broker_only"
NETWORK_MODE_BRIDGE = "bridge"
NETWORK_MODE_HOST_DECLARED = "host_declared"


def container_environment_name_is_allowed(name: str, extra_allowed_names: list[str]) -> bool:
    return (
        name in CONTAINER_ENVIRONMENT_ALLOWED_NAMES
        or name.startswith(CONTAINER_ENVIRONMENT_ALLOWED_PREFIXES)
        or name in extra_allowed_names
    )


CREDENTIAL_NAME_PATTERN = re.compile(
    r"(^|_)(API_?KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIALS?|PRIVATE_?KEY|ACCESS_?KEY|AUTH)(_|$)"
    r"|^SSH_AUTH_SOCK$",
    re.IGNORECASE,
)


def environment_name_looks_like_credential(name: str) -> bool:
    return CREDENTIAL_NAME_PATTERN.search(name) is not None


def _is_same_or_below(path: Path, directory: Path) -> bool:
    return path == directory or directory in path.parents


def reason_host_path_is_dangerous_to_mount(host_path: Path) -> Optional[str]:
    """Return why mounting this host path is refused, or None when it is acceptable."""
    resolved = Path(os.path.realpath(host_path))
    home_directory = Path(os.path.realpath(Path.home()))
    if resolved == Path(resolved.anchor):
        return "it is the filesystem root"
    if resolved.name.endswith(".sock") or "docker.sock" in resolved.name:
        return "it is a control socket such as the Docker socket"
    if _is_same_or_below(home_directory, resolved):
        return "it is the home directory or a folder containing it"
    for home_entry in DANGEROUS_HOME_ENTRIES:
        if _is_same_or_below(resolved, home_directory / home_entry):
            return f"it holds credentials or settings (~/{home_entry})"
    for allowed_exception in DANGEROUS_HOST_DIRECTORY_EXCEPTIONS:
        if _is_same_or_below(resolved, Path(allowed_exception)):
            return None
    for system_directory in DANGEROUS_HOST_DIRECTORIES:
        system_path = Path(system_directory)
        if _is_same_or_below(resolved, system_path) or _is_same_or_below(system_path, resolved):
            return f"it is or contains a system directory ({system_directory})"
    return None


class SandboxLimits(BaseModel):
    """Resource limits for the sandbox container."""

    memory: str = Field(default="2g", description="Memory limit (e.g., '2g', '512m')")
    cpus: str = Field(default="2", description="CPU limit (e.g., '2', '0.5')")


class SandboxConfig(BaseModel):
    """
    Configuration for Docker sandbox execution.

    Controls whether and how procedures run in isolated Docker containers.
    """

    # Core settings
    # Security model:
    # - enabled=None (default): Sandbox AUTO (use if available; otherwise run without isolation)
    # - enabled=True: Sandbox REQUIRED, error if Docker unavailable
    # - enabled=False: Sandbox explicitly disabled (security risk acknowledged)
    enabled: Optional[bool] = Field(
        default=None,
        description="Enable sandbox mode. None=auto, True=required, False=disabled",
    )

    # Docker image settings
    image: str = Field(
        default="tactus-sandbox:local",
        description="Docker image to use for sandbox execution",
    )

    # MCP server settings
    mcp_servers_path: str = Field(
        default="~/.tactus/mcp-servers",
        description="Path to directory containing MCP server code and dependencies",
    )

    # Additional environment variables to pass to container
    env: dict[str, str] = Field(
        default_factory=dict,
        description="Additional environment variables to pass to the container",
    )

    # Volume mount settings
    mount_current_dir: bool = Field(
        default=True,
        description="Mount current directory to /workspace:rw by default. Set false to disable.",
    )

    # Additional volume mounts
    volumes: list[str] = Field(
        default_factory=list,
        description="Additional volume mounts in 'host:container:mode' format",
    )

    # Operator-only: what the container may reach on the network.
    # - broker_only (default): no container network at all; the broker is reached over stdio
    # - bridge: a private per-run bridge network with inter-container traffic disabled
    # - host_declared: like bridge, until destination allow-lists exist
    network_mode: Literal["broker_only", "bridge", "host_declared"] = Field(
        default=NETWORK_MODE_BROKER_ONLY,
        description=(
            "What the container may reach: broker_only (no network; broker over stdio), "
            "bridge (private per-run network with internet access) or host_declared"
        ),
    )

    # Docker network used when network_mode is bridge or host_declared
    network: str = Field(
        default="bridge",
        description=(
            "Docker network for network_mode bridge/host_declared. 'bridge' creates a private "
            "per-run network; 'none' removes networking; any other value names an existing network"
        ),
    )

    # Broker transport (how the secretless runtime reaches the host broker)
    # - tcp: Standard mode using TCP sockets (works locally and in K8s/cloud)
    # - tls: TCP with TLS encryption (for production deployments)
    # - stdio: Legacy mode using stdin/stdout (deprecated due to buffering issues)
    broker_transport: str = Field(
        default="tcp",
        description="Broker transport for the runtime container: tcp, tls, or stdio (deprecated)",
    )
    broker_host: str = Field(
        default="host.docker.internal",
        description="Broker hostname for tcp/tls (as seen from inside the container)",
    )
    broker_bind_host: Optional[str] = Field(
        default=None,
        description=(
            "Bind address for the host-side broker server in tcp/tls modes. Unset means "
            "127.0.0.1 on macOS and Windows and the docker bridge gateway on Linux"
        ),
    )
    broker_port: int = Field(
        default=0,
        description="Port for the host-side broker server in tcp/tls modes (0=auto)",
    )
    broker_tls_cert_file: Optional[str] = Field(
        default=None,
        description="TLS certificate file for broker (PEM). Required when broker_transport='tls'",
    )
    broker_tls_key_file: Optional[str] = Field(
        default=None,
        description="TLS private key file for broker (PEM). Required when broker_transport='tls'",
    )

    # Resource limits
    limits: SandboxLimits = Field(
        default_factory=SandboxLimits,
        description="Resource limits for the container",
    )

    # Timeout for container execution (seconds)
    timeout: int = Field(
        default=3600,
        description="Maximum execution time in seconds before container is killed",
    )

    # Development mode: mount live Tactus source code (opt-in only)
    dev_mode: bool = Field(
        default=False,
        description=(
            "Development mode: mount live Tactus and Biblicus package source read-only instead "
            "of the baked-in versions. Off unless enabled here or by TACTUS_SANDBOX_DEV_MODE=1"
        ),
    )

    # Operator-only escape hatches (ignored when they come from procedure-supplied files)
    allow_dangerous_mounts: bool = Field(
        default=False,
        description="Allow volumes that expose the Docker socket, the home directory or system folders",
    )
    env_allow: list[str] = Field(
        default_factory=list,
        description="Extra environment variable names allowed to enter the container",
    )

    def container_has_no_network(self) -> bool:
        """True when the container runs with no network interface at all."""
        return self.network_mode == NETWORK_MODE_BROKER_ONLY or self.network == "none"

    def wants_per_run_network(self) -> bool:
        """True when each run gets its own private bridge network."""
        return self.network_mode != NETWORK_MODE_BROKER_ONLY and self.network == "bridge"

    def get_mcp_servers_path(self) -> Path:
        """Get the expanded MCP servers path."""
        return Path(self.mcp_servers_path).expanduser()

    def is_explicitly_disabled(self) -> bool:
        """
        Check if sandbox has been explicitly disabled by the user.

        Returns:
            True if user set enabled=False (acknowledging security risk).
        """
        return self.enabled is False

    def should_use_sandbox(self, docker_available: bool) -> bool:
        """
        Determine if sandbox should be used for execution.

        Args:
            docker_available: Whether Docker is available and running.

        Returns:
            True if sandbox should be used.
        """
        if self.is_explicitly_disabled():
            return False
        return docker_available

    def should_error_if_unavailable(self) -> bool:
        """
        Determine if we should error when Docker is unavailable.

        Returns:
            True if Docker unavailability should be a fatal error.
            This is True only when the user explicitly requires the sandbox (enabled=True).
        """
        return self.enabled is True

    model_config = {"arbitrary_types_allowed": True}

    @model_validator(mode="after")
    def add_default_volumes(self) -> "SandboxConfig":
        """Add default volume mounts based on config flags."""
        if self.mount_current_dir:
            # Insert at beginning so user volumes can override
            if DEFAULT_WORKSPACE_VOLUME not in self.volumes:
                self.volumes.insert(0, DEFAULT_WORKSPACE_VOLUME)
        return self


def get_default_sandbox_config() -> SandboxConfig:
    """Get the default sandbox configuration."""
    return SandboxConfig()
