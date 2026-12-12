"""
Container execution manager for sandboxed procedure execution.

Handles spawning Docker containers, passing execution requests,
and collecting results via stdio communication.
"""

import asyncio
import secrets
import json
import logging
import os
import re
import shutil
import ssl
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .config import (
    DEFAULT_WORKSPACE_VOLUME,
    SandboxConfig,
    container_environment_name_is_allowed,
    reason_host_path_is_dangerous_to_mount,
)
from .docker_manager import (
    DockerManager,
    calculate_source_hash,
    resolve_dockerfile_path,
)
from .protocol import (
    ExecutionRequest,
    ExecutionResult,
    RESULT_END_MARKER,
    RESULT_START_MARKER,
    extract_result_from_stdout,
)

logger = logging.getLogger(__name__)

SECRET_RUN_ENV_KEYS = frozenset({"TACTUS_BROKER_TOKEN"})
ENV_FILE_REMOVAL_DELAY_SECONDS = 3.0
LOOPBACK_BIND_HOST = "127.0.0.1"
SANDBOX_NETWORK_LABEL = "tactus-sandbox-created"
STALE_NETWORK_NAME_PATTERN = re.compile(r"^tactus-sandbox-[0-9a-f]{8}$")
STALE_NETWORK_MINIMUM_AGE_SECONDS = 60
NETWORK_REMOVAL_ATTEMPTS = 3
NETWORK_REMOVAL_RETRY_SECONDS = 1.0


def write_private_env_file(environment: Dict[str, str]) -> Path:
    private_directory = Path(tempfile.mkdtemp(prefix="tactus-env-"))
    env_file_path = private_directory / "run.env"
    file_descriptor = os.open(env_file_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(file_descriptor, "w", encoding="utf-8") as env_file:
        for key, value in environment.items():
            env_file.write(f"{key}={value}\n")
    return env_file_path


def remove_private_env_files(docker_command: List[str]) -> None:
    for position, argument in enumerate(docker_command[:-1]):
        if argument != "--env-file":
            continue
        env_file_path = Path(docker_command[position + 1])
        if env_file_path.name == "run.env" and env_file_path.parent.name.startswith("tactus-env-"):
            shutil.rmtree(env_file_path.parent, ignore_errors=True)


def redacted_command_text(docker_command: List[str]) -> str:
    redacted_arguments = []
    for argument in docker_command:
        key, separator, _ = argument.partition("=")
        secret_looking = any(
            marker in key.upper() for marker in ("TOKEN", "KEY", "SECRET", "PASSWORD")
        )
        redacted_arguments.append(f"{key}=<redacted>" if separator and secret_looking else argument)
    return " ".join(redacted_arguments)


def discover_docker_bridge_gateway(network_name: str = "bridge") -> Optional[str]:
    import subprocess

    try:
        completed = subprocess.run(
            [
                "docker",
                "network",
                "inspect",
                network_name,
                "--format",
                "{{range .IPAM.Config}}{{.Gateway}} {{end}}",
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    for gateway in completed.stdout.split():
        if completed.returncode == 0 and "." in gateway:
            return gateway
    return None


def resolve_broker_bind_host(configured_bind_host: Optional[str], network: str) -> str:
    if configured_bind_host:
        if configured_bind_host in ("0.0.0.0", "::"):
            logger.warning(
                "[BROKER] sandbox.broker_bind_host=%s exposes the broker on every interface; "
                "the per-run token is the only protection",
                configured_bind_host,
            )
        return configured_bind_host
    if not sys.platform.startswith("linux") or network == "host":
        return LOOPBACK_BIND_HOST
    network_to_inspect = network if network not in ("none", "default") else "bridge"
    gateway = discover_docker_bridge_gateway(network_to_inspect)
    if gateway is None:
        logger.warning(
            "[BROKER] Could not discover the docker %s gateway; binding the broker to %s, which "
            "containers on Linux cannot reach. Set sandbox.broker_bind_host to the gateway "
            "address.",
            network_to_inspect,
            LOOPBACK_BIND_HOST,
        )
        return LOOPBACK_BIND_HOST
    return gateway


_CONTAINER_LOG_RE = re.compile(
    r"^(?P<asctime>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3}) "
    r"\[(?P<level>[A-Z]+)\] "
    r"(?P<logger>[^:]+): "
    r"(?P<message>.*)$"
)

_LEVEL_MAP = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "WARN": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}


def _import_tactus_module():
    """Lazy import for the top-level tactus package."""
    import tactus

    return tactus


def _import_broker_server_components():
    """Single import for the various broker server helpers we reuse."""
    from tactus.broker.server import (
        BrokerMCPManager,
        HostToolRegistry,
        OpenAIChatBackend,
        TcpBrokerServer,
    )

    return OpenAIChatBackend, TcpBrokerServer, HostToolRegistry, BrokerMCPManager


def _import_broker_stdio_components():
    """Reuse STDIO constants without duplicating the import."""
    from tactus.broker.stdio import STDIO_REQUEST_PREFIX, STDIO_TRANSPORT_VALUE

    return STDIO_TRANSPORT_VALUE, STDIO_REQUEST_PREFIX


class SandboxError(Exception):
    """Raised when sandbox execution fails."""

    pass


class SandboxUnavailableError(SandboxError):
    """Raised when sandbox is required but Docker is unavailable."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(
            f"Docker sandbox unavailable: {reason}\n\n"
            "Cannot run procedure without container isolation.\n"
            "Either:\n"
            "  - Start Docker Desktop / Docker daemon\n"
            "  - Use --no-sandbox flag to explicitly run without isolation (security risk)\n"
            "  - Set sandbox.enabled: false in config to permanently disable (security risk)"
        )


class ContainerRunner:
    """
    Runs procedures inside Docker containers.

    Handles:
    - Building Docker command with appropriate mounts and env vars
    - Spawning container process
    - Communicating via stdio (stdin for request, stdout for result)
    - Streaming stderr for logs
    - Timeout handling
    """

    def __init__(
        self,
        config: SandboxConfig,
        broker_mcp_servers: Optional[dict[str, Any]] = None,
        mcp_servers: Optional[dict[str, Any]] = None,
    ):
        """
        Initialize container runner.

        Args:
            config: Sandbox configuration.
            broker_mcp_servers: Optional broker-hosted MCP server configs (host side).
                Deprecated: use `mcp_servers` in user config instead.
            mcp_servers: Optional MCP server configs (host side) for name propagation.
        """
        self.config = config
        self.broker_mcp_servers = broker_mcp_servers
        self.mcp_servers = mcp_servers or {}

        # Parse image name and tag from config.image (e.g., "tactus-sandbox:local").
        image_name_parts = config.image.split(":")
        image_name = image_name_parts[0] if len(image_name_parts) > 0 else "tactus-sandbox"
        image_tag = image_name_parts[1] if len(image_name_parts) > 1 else "local"

        self.docker_manager = DockerManager(
            image_name=image_name,
            image_tag=image_tag,
        )

    def _ensure_sandbox_up_to_date(self, skip_for_ide: bool = False) -> None:
        """
        Automatically rebuild sandbox if code has changed.

        This enables fast, automatic rebuilds during development without
        requiring manual `tactus sandbox rebuild` commands. Uses source
        hash for change detection with Docker layer caching for speed.

        Can be disabled by setting TACTUS_AUTO_REBUILD_SANDBOX=false or
        when running from IDE (to avoid blocking UI).

        Args:
            skip_for_ide: If True, skip rebuild (used when called from IDE)

        Raises:
            RuntimeError: If rebuild is needed but fails.
        """
        # Skip auto-rebuild in IDE to avoid blocking UI
        if skip_for_ide:
            logger.debug("Auto-rebuild skipped for IDE execution")
            return

        # Check if auto-rebuild is disabled
        auto_rebuild_env_value = os.environ.get("TACTUS_AUTO_REBUILD_SANDBOX", "true").lower()
        auto_rebuild_enabled = auto_rebuild_env_value in ("true", "1", "yes")
        if not auto_rebuild_enabled:
            logger.debug("Auto-rebuild disabled via TACTUS_AUTO_REBUILD_SANDBOX")
            return

        # Get current version and source hash
        tactus_module = _import_tactus_module()
        tactus_version = getattr(tactus_module, "__version__", None)

        # Calculate tactus root from this file's location
        # container_runner.py is in tactus/sandbox/, so root is 2 levels up
        tactus_root = Path(__file__).parent.parent.parent

        dockerfile_path, build_mode = resolve_dockerfile_path(tactus_root)
        current_hash = None
        if build_mode == "source":
            current_hash = calculate_source_hash(tactus_root)
        else:
            logger.info("[SANDBOX] No source tree detected, using PyPI-based sandbox image build")

        # Check if rebuild is needed
        if self.docker_manager.needs_rebuild(tactus_version, current_hash):
            logger.info("Sandbox image missing or outdated, rebuilding...")

            # Build with source hash
            success, msg = self.docker_manager.build_image(
                dockerfile_path=dockerfile_path,
                context_path=tactus_root,
                version=tactus_version,
                source_hash=current_hash,
                verbose=False,
            )

            if not success:
                raise RuntimeError(f"Failed to rebuild sandbox: {msg}")

            logger.info("Sandbox rebuilt successfully")
        else:
            logger.debug("Sandbox is up to date")

    @staticmethod
    def _sanitize_mcp_servers_for_container(
        mcp_servers: Optional[dict[str, Any]],
    ) -> dict[str, dict[str, Any]]:
        """
        Produce a name-only MCP server map safe to pass into the container.

        Each server name is mapped to {"broker": True} to force broker-backed usage.
        """
        if not mcp_servers:
            return {}
        sanitized: dict[str, dict[str, Any]] = {}
        for name in mcp_servers.keys():
            if not name:
                continue
            sanitized[str(name)] = {"broker": True}
        return sanitized

    def _find_tactus_source_dir(self) -> Optional[Path]:
        """
        Find the Tactus source directory for development mode.

        Searches in order:
        1. TACTUS_DEV_PATH environment variable
        2. Directory containing the tactus module (via __file__)
        3. Current working directory if it contains tactus/ subdirectory

        Returns:
            Path to Tactus repository root, or None if not found.
        """
        # Option 1: Explicit environment variable
        env_path = os.environ.get("TACTUS_DEV_PATH")
        if env_path:
            path = Path(env_path).resolve()
            if path.exists() and (path / "tactus").is_dir():
                return path

        # Option 2: Find via the tactus module location
        try:
            tactus_module = _import_tactus_module()

            tactus_module_path = Path(tactus_module.__file__).resolve()
            # Go up from tactus/__init__.py to the repo root
            repo_root = tactus_module_path.parent.parent
            if (repo_root / "tactus").is_dir() and (repo_root / "pyproject.toml").exists():
                return repo_root
        except Exception as exc:
            logger.debug("Unable to locate Tactus source via module path: %s", exc)

        # Option 3: Check current working directory
        cwd = Path.cwd()
        if (cwd / "tactus").is_dir() and (cwd / "pyproject.toml").exists():
            return cwd

        return None

    def _find_biblicus_source_dir(self, tactus_src_dir: Optional[Path] = None) -> Optional[Path]:
        """
        Find the Biblicus source directory for development mode.

        Searches in order:
        1. BIBLICUS_DEV_PATH environment variable
        2. Directory containing the biblicus module (via __file__)
        3. Sibling repo next to Tactus source (../Biblicus)

        Returns:
            Path to Biblicus repository root, or None if not found.
        """
        env_path = os.environ.get("BIBLICUS_DEV_PATH")
        if env_path:
            path = Path(env_path).resolve()
            if (path / "src" / "biblicus").is_dir():
                return path

        try:
            import biblicus

            biblicus_module_path = Path(biblicus.__file__).resolve()
            repo_root = biblicus_module_path.parents[2]
            if (repo_root / "src" / "biblicus").is_dir():
                return repo_root
        except Exception as exc:
            logger.debug("Unable to locate Biblicus source via module path: %s", exc)

        if tactus_src_dir:
            sibling = tactus_src_dir.parent / "Biblicus"
            if (sibling / "src" / "biblicus").is_dir():
                return sibling

        return None

    def _effective_broker_transport(self) -> str:
        """Broker transport actually used: network-less runs always use stdio."""
        configured_transport = (self.config.broker_transport or "stdio").lower()
        if self.config.network_mode != "broker_only":
            return configured_transport
        if configured_transport == "tls":
            raise SandboxError(
                "sandbox.broker_transport='tls' needs container networking. Set "
                "sandbox.network_mode to 'bridge' to use it."
            )
        return "stdio"

    async def _docker_cli(self, arguments: List[str]) -> tuple[int, str]:
        """Run one docker CLI command and return its exit code and standard output."""
        process = await asyncio.create_subprocess_exec(
            "docker",
            *arguments,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        standard_output, _ = await process.communicate()
        return process.returncode or 0, standard_output.decode("utf-8", errors="replace")

    async def _create_run_network(self, network_name: str) -> None:
        creation_epoch_seconds = int(time.time())
        exit_code, _ = await self._docker_cli(
            [
                "network",
                "create",
                "--driver",
                "bridge",
                "--opt",
                "com.docker.network.bridge.enable_icc=false",
                "--label",
                f"{SANDBOX_NETWORK_LABEL}={creation_epoch_seconds}",
                network_name,
            ]
        )
        if exit_code != 0:
            raise SandboxError(f"Could not create the sandbox network {network_name}")

    async def _remove_run_network(self, network_name: str) -> None:
        for attempt in range(NETWORK_REMOVAL_ATTEMPTS):
            try:
                exit_code, _ = await self._docker_cli(["network", "rm", network_name])
            except Exception:
                logger.debug("[SANDBOX] Could not remove network %s", network_name, exc_info=True)
                return
            if exit_code == 0:
                return
            if attempt + 1 < NETWORK_REMOVAL_ATTEMPTS:
                await asyncio.sleep(NETWORK_REMOVAL_RETRY_SECONDS)
        logger.warning("[SANDBOX] Could not remove the sandbox network %s", network_name)

    async def _remove_stale_run_networks(self) -> None:
        """Remove leftover per-run networks from earlier runs that ended without cleanup."""
        try:
            exit_code, listing = await self._docker_cli(
                [
                    "network",
                    "ls",
                    "--filter",
                    f"label={SANDBOX_NETWORK_LABEL}",
                    "--format",
                    '{{.Name}} {{index .Labels "' + SANDBOX_NETWORK_LABEL + '"}}',
                ]
            )
            if exit_code != 0:
                return
            current_epoch_seconds = time.time()
            for listing_line in listing.splitlines():
                name_and_created = listing_line.split()
                if len(name_and_created) != 2:
                    continue
                network_name, created_text = name_and_created
                if not STALE_NETWORK_NAME_PATTERN.match(network_name) or not created_text.isdigit():
                    continue
                if current_epoch_seconds - int(created_text) < STALE_NETWORK_MINIMUM_AGE_SECONDS:
                    continue
                await self._docker_cli(["network", "rm", network_name])
        except Exception:
            logger.debug("[SANDBOX] Stale network cleanup failed", exc_info=True)

    def _build_docker_command(
        self,
        working_dir: Path,
        mcp_servers_path: Optional[Path] = None,
        extra_env: Optional[Dict[str, str]] = None,
        execution_id: Optional[str] = None,
        callback_url: Optional[str] = None,
        volume_base_dir: Optional[Path] = None,
        network_name: Optional[str] = None,
        host_gateway_address: Optional[str] = None,
    ) -> List[str]:
        """
        Build the docker run command.

        Args:
            working_dir: Host directory to mount as workspace
            mcp_servers_path: Optional path to MCP servers directory
            extra_env: Additional environment variables
            execution_id: Unique execution ID for container naming
        Returns:
            List of command arguments for subprocess.
        """
        # Generate container name: tactus-sandbox-{execution_id}
        container_name = (
            f"tactus-sandbox-{execution_id}"
            if execution_id
            else f"tactus-sandbox-{uuid.uuid4().hex[:8]}"
        )

        docker_command = [
            "docker",
            "run",
            "--rm",  # Remove container after exit
            "-i",  # Interactive (keep stdin open)
            "--name",
            container_name,
        ]

        if network_name is None:
            network_name = "none" if self.config.container_has_no_network() else self.config.network
        docker_command.extend(["--network", network_name])

        # Containers with a network need host.docker.internal to reach the broker over TCP/TLS.
        # It is skipped when there is no network, so the broker is the only host service in reach.
        if (
            network_name != "none"
            and self.config.broker_host == "host.docker.internal"
            and sys.platform.startswith("linux")
        ):
            docker_command.extend(
                [
                    "--add-host",
                    f"host.docker.internal:{host_gateway_address or 'host-gateway'}",
                ]
            )

        # Resource limits
        if self.config.limits.memory:
            docker_command.extend(["--memory", self.config.limits.memory])
        if self.config.limits.cpus:
            docker_command.extend(["--cpus", self.config.limits.cpus])

        # Working directory mount is handled by SandboxConfig.add_default_volumes()
        # which adds ".:/workspace:rw" to config.volumes (unless mount_current_dir=False)

        # Mount MCP servers if available
        if mcp_servers_path and mcp_servers_path.exists():
            docker_command.extend(["-v", f"{mcp_servers_path}:/mcp-servers:ro"])

        # Development mode (explicit opt-in): mount only package source directories
        if self.config.dev_mode:
            mounted_host_paths = []
            tactus_src_dir = self._find_tactus_source_dir()
            if tactus_src_dir:
                tactus_package_dir = tactus_src_dir / "tactus"
                docker_command.extend(["-v", f"{tactus_package_dir}:/app/tactus:ro"])
                mounted_host_paths.append(str(tactus_package_dir))
                biblicus_src_dir = self._find_biblicus_source_dir(tactus_src_dir)
                if biblicus_src_dir:
                    biblicus_package_source_dir = biblicus_src_dir / "src"
                    docker_command.extend(
                        ["-v", f"{biblicus_package_source_dir}:/app/biblicus/src:ro"]
                    )
                    mounted_host_paths.append(str(biblicus_package_source_dir))
                    existing_pythonpath = self.config.env.get("PYTHONPATH", "")
                    pythonpath_entries = ["/app/biblicus/src"]
                    if existing_pythonpath:
                        pythonpath_entries.append(existing_pythonpath)
                    self.config.env["PYTHONPATH"] = ":".join(pythonpath_entries)
                logger.warning(
                    "[DEV MODE] Mounting host source read-only into the container: %s",
                    ", ".join(mounted_host_paths),
                )
            else:
                logger.warning(
                    "[DEV MODE] Could not locate Tactus source directory, using baked-in version"
                )

        # Additional configured volumes (operator-only), refusing dangerous host paths
        for volume in self.config.volumes:
            normalized_volume = self._normalize_volume_spec(volume, base_dir=volume_base_dir)
            self._refuse_dangerous_volume(volume, normalized_volume)
            logger.info("[SANDBOX] Mounting volume: %s", normalized_volume)
            docker_command.extend(["-v", normalized_volume])

        # User-configured additional env vars
        for key, value in self.config.env.items():
            if not container_environment_name_is_allowed(key, self.config.env_allow):
                logger.warning(
                    "[SANDBOX] Not passing env var into container (not on the allow-list; "
                    "operators can add it to sandbox.env_allow): %s",
                    key,
                )
                continue
            docker_command.extend(["--env", f"{key}={value}"])

        # Optional per-run callback URL for HTTP event streaming (IDE).
        if callback_url:
            docker_command.extend(["--env", f"TACTUS_CALLBACK_URL={callback_url}"])

        # Extra env vars for this run; secrets travel in a private env file, never in argv.
        if extra_env:
            secret_env = {k: v for k, v in extra_env.items() if k in SECRET_RUN_ENV_KEYS}
            for key, value in extra_env.items():
                if key not in secret_env:
                    docker_command.extend(["--env", f"{key}={value}"])
            if secret_env:
                docker_command.extend(["--env-file", str(write_private_env_file(secret_env))])

        # Working directory inside container
        docker_command.extend(["-w", "/workspace"])

        # Image name
        docker_command.append(self.config.image)

        return docker_command

    def _refuse_dangerous_volume(self, original_volume: str, normalized_volume: str) -> None:
        if self.config.allow_dangerous_mounts or original_volume == DEFAULT_WORKSPACE_VOLUME:
            return
        host_part = normalized_volume.split(":")[0]
        if not host_part.startswith("/"):
            return
        reason = reason_host_path_is_dangerous_to_mount(Path(host_part))
        if reason:
            raise SandboxError(
                f"Refusing to mount {host_part}: {reason}. "
                "Set sandbox.allow_dangerous_mounts: true in your user configuration to allow it."
            )

    def _normalize_volume_spec(self, volume: str, base_dir: Optional[Path]) -> str:
        """
        Normalize a docker volume spec.

        Docker only accepts absolute host paths for bind mounts. For convenience,
        allow sidecar configs to use relative paths and normalize them here.

        Expected formats:
          - /abs/host:/container[:mode]
          - ./rel/host:/container[:mode]
          - ../rel/host:/container[:mode]
          - volume_name:/container[:mode]  (left unchanged)
        """
        # Basic split: host:container[:mode]
        volume_parts = volume.split(":")
        if len(volume_parts) < 2:
            return volume

        host_path_raw = volume_parts[0]
        container_path = volume_parts[1]
        mount_mode = volume_parts[2] if len(volume_parts) > 2 else None

        host_is_path = (
            host_path_raw.startswith(("/", "./", "../", "~"))
            or host_path_raw == "."
            or host_path_raw == ".."
        )
        if not host_is_path:
            # Named volume (or other special form) - leave unchanged
            return volume

        host_path = Path(host_path_raw).expanduser()
        if not host_path.is_absolute():
            host_path = (base_dir or Path.cwd()) / host_path
        host_path = host_path.resolve()

        if mount_mode:
            return f"{host_path}:{container_path}:{mount_mode}"
        return f"{host_path}:{container_path}"

    async def run(
        self,
        source: str,
        params: Optional[Dict[str, Any]] = None,
        source_file_path: Optional[str] = None,
        working_dir: Optional[Path] = None,
        format: str = "lua",
        task_name: Optional[str] = None,
        event_handler: Optional[Callable[[Dict[str, Any]], None]] = None,
        callback_url: Optional[str] = None,
        run_id: Optional[str] = None,
        control_handler: Optional[Callable[[dict], Any]] = None,
        llm_backend_config: Optional[Dict[str, Any]] = None,
        operator_policy_source: Optional[str] = None,
        operator_policy_source_label: Optional[str] = None,
        accept_changed_policy: bool = False,
        lua_sandbox_limits: Optional[Dict[str, Any]] = None,
    ) -> ExecutionResult:
        """
        Execute a procedure in a sandboxed container.

        Args:
            source: Procedure source code (.tac content)
            params: Input parameters for the procedure
            source_file_path: Original source file path (for error messages)
            working_dir: Working directory to use (default: temp directory)
            format: Source format ("lua" for .tac files, "yaml" for legacy)
            event_handler: Optional host callback for streaming events from the container
            callback_url: Optional HTTP callback URL for streaming events
            run_id: Optional run ID for checkpoint isolation across executions
            control_handler: Optional callback for handling container HITL requests
            llm_backend_config: Optional config for broker's LLM backend (provider-agnostic)
            operator_policy_source: Operator Dogwood policy text, decided on the host
            operator_policy_source_label: Name of the operator policy, for errors
            accept_changed_policy: Resume even if a policy changed while the run was paused

        Returns:
            ExecutionResult with status, result/error, and metadata.
        """
        # Ensure sandbox is up to date (auto-rebuild if code changed)
        # Skip for IDE to avoid blocking UI - IDE has its own rebuild mechanism
        skip_rebuild_for_ide_execution = (event_handler is not None) or (callback_url is not None)
        self._ensure_sandbox_up_to_date(skip_for_ide=skip_rebuild_for_ide_execution)

        execution_identifier = str(uuid.uuid4())[:8]
        start_timestamp = time.time()
        broker_server = None
        docker_cmd: List[str] = []
        run_network_pending_removal: Optional[str] = None
        broker_bind_host: Optional[str] = None

        # Create temporary workspace if not provided
        temp_workspace_path = None
        if working_dir is None:
            temp_workspace_path = tempfile.mkdtemp(prefix="tactus-sandbox-")
            working_dir = Path(temp_workspace_path)

            # If we have a source file, copy its directory contents
            if source_file_path:
                source_parent_dir = Path(source_file_path).parent
                if source_parent_dir.exists():
                    for item in source_parent_dir.iterdir():
                        if item.is_file():
                            shutil.copy2(item, working_dir / item.name)
                        elif item.is_dir() and not item.name.startswith("."):
                            shutil.copytree(item, working_dir / item.name)

        try:
            # Get MCP servers path
            mcp_path = self.config.get_mcp_servers_path()

            # Resolve relative bind-mount paths in sandbox.volumes relative to the procedure file
            # when available (makes sidecar configs portable).
            volume_base_dir = None
            if source_file_path:
                try:
                    volume_base_dir = Path(source_file_path).resolve().parent
                except Exception:
                    volume_base_dir = None

            # Configure broker transport for this run.
            broker_transport = self._effective_broker_transport()
            broker_env: dict[str, str]

            if self.config.network_mode == "host_declared":
                logger.warning(
                    "[SANDBOX] sandbox.network_mode=host_declared has no destination allow-list "
                    "yet, so the container can reach the internet like network_mode=bridge"
                )
            if self.config.wants_per_run_network():
                await self._remove_stale_run_networks()
                run_network_name = f"tactus-sandbox-{execution_identifier}"
                await self._create_run_network(run_network_name)
                run_network_pending_removal = run_network_name
            else:
                run_network_name = None

            # Load host MCP servers from user config if not provided
            broker_mcp_servers = self.broker_mcp_servers
            if broker_mcp_servers is None:
                try:
                    from tactus.core.config_manager import ConfigManager

                    broker_mcp_servers = ConfigManager().load_host_mcp_servers()
                except Exception:
                    broker_mcp_servers = {}

            from tactus.policy.host_policy_service import HostPolicyService

            host_policy_service = HostPolicyService(
                operator_policy_source=operator_policy_source,
                operator_policy_source_label=operator_policy_source_label,
                run_identifier_for_history=run_id,
                accept_changed_policy=accept_changed_policy,
            )

            if broker_transport == "stdio":
                STDIO_TRANSPORT_VALUE, _ = _import_broker_stdio_components()

                broker_env = {"TACTUS_BROKER_SOCKET": STDIO_TRANSPORT_VALUE}
            elif broker_transport in ("tcp", "tls"):
                if self.config.container_has_no_network():
                    raise SandboxError(
                        "sandbox.broker_transport requires container networking. "
                        "Set sandbox.network_mode to 'bridge' and sandbox.network to 'bridge' "
                        "(or another non-'none' network)."
                    )

                OpenAIChatBackend, TcpBrokerServer, _, _ = _import_broker_server_components()

                ssl_context = None
                if broker_transport == "tls":
                    if not self.config.broker_tls_cert_file or not self.config.broker_tls_key_file:
                        raise SandboxError(
                            "sandbox.broker_transport='tls' requires "
                            "sandbox.broker_tls_cert_file and sandbox.broker_tls_key_file"
                        )
                    ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                    ssl_context.load_cert_chain(
                        certfile=self.config.broker_tls_cert_file,
                        keyfile=self.config.broker_tls_key_file,
                    )

                # Extract OpenAI-specific config if provided
                openai_key = None
                if llm_backend_config:
                    openai_key = llm_backend_config.get("openai_api_key")

                broker_access_token = secrets.token_urlsafe(32)
                broker_bind_host = await asyncio.to_thread(
                    resolve_broker_bind_host,
                    self.config.broker_bind_host,
                    run_network_name or self.config.network,
                )
                broker_server = TcpBrokerServer(
                    access_token=broker_access_token,
                    host=broker_bind_host,
                    port=self.config.broker_port,
                    ssl_context=ssl_context,
                    openai_backend=OpenAIChatBackend(api_key=openai_key),
                    broker_mcp_servers=broker_mcp_servers,
                    event_handler=event_handler,
                    control_handler=control_handler,
                    policy_handler=host_policy_service.handle_policy_message,
                )
                await broker_server.start()
                if broker_server.bound_port is None:
                    raise SandboxError("Failed to determine TCP broker listen port")

                scheme = "tls" if broker_transport == "tls" else "tcp"
                broker_env = {
                    "TACTUS_BROKER_SOCKET": (
                        f"{scheme}://{self.config.broker_host}:" f"{broker_server.bound_port}"
                    ),
                    "TACTUS_BROKER_TOKEN": broker_access_token,
                }
            else:
                raise SandboxError(
                    f"Unsupported sandbox.broker_transport: {self.config.broker_transport!r}"
                )
            docker_cmd = self._build_docker_command(
                working_dir=working_dir,
                mcp_servers_path=mcp_path if mcp_path.exists() else None,
                extra_env=broker_env,
                execution_id=execution_identifier,
                callback_url=callback_url,
                volume_base_dir=volume_base_dir,
                network_name=run_network_name
                or ("none" if self.config.container_has_no_network() else None),
                host_gateway_address=(
                    broker_bind_host
                    if run_network_name and not self.config.broker_bind_host
                    else None
                ),
            )

            logger.debug("Docker command: %s", redacted_command_text(docker_cmd))

            # Create execution request
            sanitized_mcp_servers = self._sanitize_mcp_servers_for_container(self.mcp_servers)
            if not sanitized_mcp_servers and broker_mcp_servers:
                sanitized_mcp_servers = self._sanitize_mcp_servers_for_container(broker_mcp_servers)
            request = ExecutionRequest(
                source=source,
                working_dir="/workspace",
                params=params or {},
                execution_id=execution_identifier,
                run_id=run_id,
                source_file_path=source_file_path,
                format=format,
                task_name=task_name,
                mcp_servers=sanitized_mcp_servers or None,
                host_decides_policy=True,
                lua_sandbox_limits=lua_sandbox_limits or None,
            )

            # Run container
            # If TCP broker is active, run it concurrently with the container
            if broker_transport in ("tcp", "tls") and broker_server is not None:

                async def run_broker_server():
                    """Serve broker connections until explicitly closed."""
                    try:
                        await broker_server.serve()
                    except Exception:
                        # Broker server was closed (expected on cleanup)
                        pass

                # Run broker and container concurrently
                broker_task = asyncio.create_task(run_broker_server())
                try:
                    result = await self._run_container(
                        docker_cmd,
                        request,
                        timeout=self.config.timeout,
                        event_handler=event_handler,
                        control_handler=control_handler,
                        llm_backend_config=llm_backend_config,
                        broker_mcp_servers=broker_mcp_servers,
                        policy_handler=host_policy_service.handle_policy_message,
                    )
                finally:
                    try:
                        await broker_server.aclose()
                        broker_server = None
                    except Exception:
                        logger.debug("[BROKER] Failed to close broker server", exc_info=True)
                    # Cancel broker task when container finishes
                    broker_task.cancel()
                    try:
                        await broker_task
                    except asyncio.CancelledError:
                        logger.debug("[BROKER] Broker task cancelled after container completion")
            else:
                result = await self._run_container(
                    docker_cmd,
                    request,
                    timeout=self.config.timeout,
                    event_handler=event_handler,
                    control_handler=control_handler,
                    llm_backend_config=llm_backend_config,
                    broker_mcp_servers=broker_mcp_servers,
                    policy_handler=host_policy_service.handle_policy_message,
                )

            result.duration_seconds = time.time() - start_timestamp
            return result

        except asyncio.TimeoutError:
            return ExecutionResult.timeout(
                duration_seconds=time.time() - start_timestamp,
            )
        except Exception as e:
            logger.exception("Sandbox execution failed: %s", e)
            return ExecutionResult.failure(
                error=str(e),
                error_type=type(e).__name__,
                duration_seconds=time.time() - start_timestamp,
            )
        finally:
            remove_private_env_files(docker_cmd)
            if run_network_pending_removal is not None:
                await self._remove_run_network(run_network_pending_removal)
            if broker_server is not None:
                try:
                    await broker_server.aclose()
                except Exception:
                    logger.debug("[BROKER] Failed to close broker server", exc_info=True)

            # Cleanup temp directory
            if temp_workspace_path:
                try:
                    shutil.rmtree(temp_workspace_path)
                except Exception as e:  # pragma: no cover
                    logger.warning("Failed to cleanup temp dir: %s", e)  # pragma: no cover

    async def _run_container(
        self,
        docker_cmd: List[str],
        request: ExecutionRequest,
        timeout: int,
        event_handler: Optional[Callable[[Dict[str, Any]], None]] = None,
        control_handler: Optional[Callable[[dict], Any]] = None,
        llm_backend_config: Optional[Dict[str, Any]] = None,
        broker_mcp_servers: Optional[Dict[str, Any]] = None,
        policy_handler: Optional[Callable[[dict], dict]] = None,
    ) -> ExecutionResult:
        """
        Run the container and communicate via stdio.

        Args:
            docker_cmd: Docker command to execute
            request: Execution request to send
            timeout: Timeout in seconds

        Returns:
            ExecutionResult from container.
        """
        broker_transport = self._effective_broker_transport()

        stdio_request_prefix: Optional[str] = None
        if broker_transport == "stdio":
            OpenAIChatBackend, _, HostToolRegistry, BrokerMCPManager = (
                _import_broker_server_components()
            )
            _, stdio_request_prefix = _import_broker_stdio_components()

            # Extract OpenAI-specific config if provided
            openai_key = None
            if llm_backend_config:
                openai_key = llm_backend_config.get("openai_api_key")

            openai_backend = OpenAIChatBackend(api_key=openai_key)
            tool_registry = HostToolRegistry.default()
            mcp_manager = BrokerMCPManager(broker_mcp_servers) if broker_mcp_servers else None

            async def send_event(writer: asyncio.StreamWriter, event: dict[str, Any]) -> None:
                if writer.is_closing():
                    return
                try:
                    writer.write(
                        (
                            json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
                        ).encode("utf-8")
                    )
                    await writer.drain()
                except (BrokenPipeError, ConnectionResetError):
                    return

            from tactus.broker.payload_checks import (
                emitted_event_problem,
                sandboxed_control_request,
            )
            from tactus.broker.server import _ObservedStreamWriter, _TerminalEventObserver
            from tactus.broker.tickets import HostPolicyTicketGate

            ticket_gate = (
                HostPolicyTicketGate(policy_handler) if policy_handler is not None else None
            )

            async def handle_broker_request(
                writer: asyncio.StreamWriter, request_payload: dict[str, Any]
            ) -> None:
                request_method = request_payload.get("method")
                request_params = request_payload.get("params") or {}
                ticket = None
                observer = None
                if (
                    ticket_gate is not None
                    and isinstance(request_method, str)
                    and isinstance(request_params, dict)
                ):
                    refusal, ticket = ticket_gate.redeem(request_method, request_params)
                    if refusal is not None:
                        await send_event(
                            writer,
                            {
                                "id": str(request_payload.get("id") or ""),
                                "event": "error",
                                "error": refusal,
                            },
                        )
                        return
                    if ticket is not None:
                        observer = _TerminalEventObserver()
                        writer = _ObservedStreamWriter(writer, observer)
                try:
                    await handle_gated_broker_request(writer, request_payload)
                finally:
                    if ticket_gate is not None and observer is not None:
                        ticket_gate.record_outcome(ticket, observer.terminal_event)

            async def handle_gated_broker_request(
                writer: asyncio.StreamWriter, request_payload: dict[str, Any]
            ) -> None:
                request_id = request_payload.get("id") or ""
                request_method = request_payload.get("method")
                request_params = request_payload.get("params") or {}

                if not isinstance(request_id, str) or not isinstance(request_method, str):
                    await send_event(
                        writer,
                        {
                            "id": str(request_id) if request_id else "",
                            "event": "error",
                            "error": {"type": "BadRequest", "message": "Missing id/method"},
                        },
                    )
                    return

                if request_method == "events.emit":
                    event = (
                        request_params.get("event") if isinstance(request_params, dict) else None
                    )
                    event_problem = emitted_event_problem(event)
                    if event_problem is not None:
                        await send_event(
                            writer,
                            {
                                "id": request_id,
                                "event": "error",
                                "error": {"type": "BadRequest", "message": event_problem},
                            },
                        )
                        return
                    if event_handler is not None:
                        try:
                            event_handler(event)
                        except Exception:
                            logger.debug("[BROKER] event_handler raised", exc_info=True)
                    await send_event(
                        writer,
                        {"id": request_id, "event": "done", "data": {"ok": True}},
                    )
                    return

                if request_method == "policy.request":
                    policy_message = (
                        request_params.get("message") if isinstance(request_params, dict) else None
                    )
                    if policy_handler is None:
                        policy_answer = {"ok": False, "error": "this broker does not decide policy"}
                    elif not isinstance(policy_message, dict):
                        policy_answer = {"ok": False, "error": "params.message must be an object"}
                    else:
                        policy_answer = ticket_gate.answer_policy_request(request_params)
                    await send_event(
                        writer, {"id": request_id, "event": "done", "data": policy_answer}
                    )
                    return

                if request_method == "control.request":
                    request_data, request_problem = sandboxed_control_request(
                        request_params.get("request") if isinstance(request_params, dict) else None
                    )
                    if request_data is None:
                        await send_event(
                            writer,
                            {
                                "id": request_id,
                                "event": "error",
                                "error": {"type": "BadRequest", "message": request_problem},
                            },
                        )
                        return
                    if control_handler is not None:
                        try:
                            # Send delivered event
                            await send_event(writer, {"id": request_id, "event": "delivered"})

                            # Call control handler and await response
                            response_data = await control_handler(request_data)

                            # Send response event
                            await send_event(
                                writer,
                                {
                                    "id": request_id,
                                    "event": "response",
                                    "data": response_data,
                                },
                            )
                        except asyncio.TimeoutError:
                            await send_event(
                                writer,
                                {
                                    "id": request_id,
                                    "event": "timeout",
                                    "data": {"timed_out": True},
                                },
                            )
                        except Exception as e:
                            logger.debug("[BROKER] control.request handler raised", exc_info=True)
                            await send_event(
                                writer,
                                {
                                    "id": request_id,
                                    "event": "error",
                                    "error": {"message": str(e)},
                                },
                            )
                    else:
                        await send_event(
                            writer,
                            {
                                "id": request_id,
                                "event": "error",
                                "error": {"message": "No control handler configured"},
                            },
                        )
                    return

                if request_method == "tool.call":
                    tool_name = (
                        request_params.get("name") if isinstance(request_params, dict) else None
                    )
                    tool_args = (
                        request_params.get("args") if isinstance(request_params, dict) else None
                    )
                    if tool_args is None:
                        tool_args = {}

                    if not isinstance(tool_name, str) or not tool_name:
                        await send_event(
                            writer,
                            {
                                "id": request_id,
                                "event": "error",
                                "error": {
                                    "type": "BadRequest",
                                    "message": "params.name must be a string",
                                },
                            },
                        )
                        return
                    if not isinstance(tool_args, dict):
                        await send_event(
                            writer,
                            {
                                "id": request_id,
                                "event": "error",
                                "error": {
                                    "type": "BadRequest",
                                    "message": "params.args must be an object",
                                },
                            },
                        )
                        return

                    try:
                        result = tool_registry.call(tool_name, tool_args)
                    except KeyError:
                        await send_event(
                            writer,
                            {
                                "id": request_id,
                                "event": "error",
                                "error": {
                                    "type": "ToolNotAllowed",
                                    "message": f"Tool not allowlisted: {tool_name}",
                                },
                            },
                        )
                        return
                    except Exception as e:
                        logger.debug("[BROKER] tool.call error", exc_info=True)
                        await send_event(
                            writer,
                            {
                                "id": request_id,
                                "event": "error",
                                "error": {"type": type(e).__name__, "message": str(e)},
                            },
                        )
                        return

                    await send_event(
                        writer,
                        {"id": request_id, "event": "done", "data": {"result": result}},
                    )
                    return

                if request_method == "mcp.list_tools":
                    server_name = (
                        request_params.get("server") if isinstance(request_params, dict) else None
                    )
                    if not isinstance(server_name, str) or not server_name:
                        await send_event(
                            writer,
                            {
                                "id": request_id,
                                "event": "error",
                                "error": {
                                    "type": "BadRequest",
                                    "message": "params.server must be a string",
                                },
                            },
                        )
                        return
                    if mcp_manager is None:
                        await send_event(
                            writer,
                            {
                                "id": request_id,
                                "event": "error",
                                "error": {
                                    "type": "MCPNotConfigured",
                                    "message": "No broker MCP servers configured",
                                },
                            },
                        )
                        return
                    try:
                        tools = await mcp_manager.list_tools(server_name)
                    except Exception as e:
                        await send_event(
                            writer,
                            {
                                "id": request_id,
                                "event": "error",
                                "error": {"type": type(e).__name__, "message": str(e)},
                            },
                        )
                        return
                    await send_event(
                        writer,
                        {"id": request_id, "event": "done", "data": {"tools": tools}},
                    )
                    return

                if request_method == "mcp.call_tool":
                    server_name = (
                        request_params.get("server") if isinstance(request_params, dict) else None
                    )
                    tool_name = (
                        request_params.get("name") if isinstance(request_params, dict) else None
                    )
                    tool_args = (
                        request_params.get("args") if isinstance(request_params, dict) else None
                    )
                    if tool_args is None:
                        tool_args = {}

                    if not isinstance(server_name, str) or not server_name:
                        await send_event(
                            writer,
                            {
                                "id": request_id,
                                "event": "error",
                                "error": {
                                    "type": "BadRequest",
                                    "message": "params.server must be a string",
                                },
                            },
                        )
                        return
                    if not isinstance(tool_name, str) or not tool_name:
                        await send_event(
                            writer,
                            {
                                "id": request_id,
                                "event": "error",
                                "error": {
                                    "type": "BadRequest",
                                    "message": "params.name must be a string",
                                },
                            },
                        )
                        return
                    if not isinstance(tool_args, dict):
                        await send_event(
                            writer,
                            {
                                "id": request_id,
                                "event": "error",
                                "error": {
                                    "type": "BadRequest",
                                    "message": "params.args must be an object",
                                },
                            },
                        )
                        return
                    if mcp_manager is None:
                        await send_event(
                            writer,
                            {
                                "id": request_id,
                                "event": "error",
                                "error": {
                                    "type": "MCPNotConfigured",
                                    "message": "No broker MCP servers configured",
                                },
                            },
                        )
                        return
                    try:
                        result = await mcp_manager.call_tool(server_name, tool_name, tool_args)
                    except Exception as e:
                        await send_event(
                            writer,
                            {
                                "id": request_id,
                                "event": "error",
                                "error": {"type": type(e).__name__, "message": str(e)},
                            },
                        )
                        return
                    await send_event(
                        writer,
                        {"id": request_id, "event": "done", "data": {"result": result}},
                    )
                    return

                if request_method != "llm.chat":
                    await send_event(
                        writer,
                        {
                            "id": request_id,
                            "event": "error",
                            "error": {
                                "type": "MethodNotFound",
                                "message": f"Unknown method: {request_method}",
                            },
                        },
                    )
                    return

                provider = (
                    request_params.get("provider") if isinstance(request_params, dict) else None
                ) or "openai"
                if provider != "openai":
                    await send_event(
                        writer,
                        {
                            "id": request_id,
                            "event": "error",
                            "error": {
                                "type": "UnsupportedProvider",
                                "message": f"Unsupported provider: {provider}",
                            },
                        },
                    )
                    return

                model = request_params.get("model") if isinstance(request_params, dict) else None
                messages = (
                    request_params.get("messages") if isinstance(request_params, dict) else None
                )
                stream = (
                    bool(request_params.get("stream", False))
                    if isinstance(request_params, dict)
                    else False
                )
                temperature = (
                    request_params.get("temperature") if isinstance(request_params, dict) else None
                )
                max_tokens = (
                    request_params.get("max_tokens") if isinstance(request_params, dict) else None
                )

                if not isinstance(model, str) or not model:
                    await send_event(
                        writer,
                        {
                            "id": request_id,
                            "event": "error",
                            "error": {
                                "type": "BadRequest",
                                "message": "params.model must be a string",
                            },
                        },
                    )
                    return
                if not isinstance(messages, list):
                    await send_event(
                        writer,
                        {
                            "id": request_id,
                            "event": "error",
                            "error": {
                                "type": "BadRequest",
                                "message": "params.messages must be a list",
                            },
                        },
                    )
                    return

                try:
                    if stream:
                        stream_iter = await openai_backend.chat(
                            model=model,
                            messages=messages,
                            temperature=temperature,
                            max_tokens=max_tokens,
                            stream=True,
                        )
                        accumulated_text = ""
                        async for chunk in stream_iter:
                            try:
                                delta = chunk.choices[0].delta
                                text = getattr(delta, "content", None)
                            except Exception:
                                text = None

                            if not text:
                                continue

                            accumulated_text += text
                            await send_event(
                                writer,
                                {
                                    "id": request_id,
                                    "event": "delta",
                                    "data": {"text": text},
                                },
                            )

                        await send_event(
                            writer,
                            {
                                "id": request_id,
                                "event": "done",
                                "data": {
                                    "text": accumulated_text,
                                    "usage": {
                                        "prompt_tokens": 0,
                                        "completion_tokens": 0,
                                        "total_tokens": 0,
                                    },
                                },
                            },
                        )
                        return

                    resp = await openai_backend.chat(
                        model=model,
                        messages=messages,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        stream=False,
                    )
                    text = ""
                    try:
                        text = resp.choices[0].message.content or ""
                    except Exception:
                        text = ""

                    await send_event(
                        writer,
                        {
                            "id": request_id,
                            "event": "done",
                            "data": {
                                "text": text,
                                "usage": {
                                    "prompt_tokens": 0,
                                    "completion_tokens": 0,
                                    "total_tokens": 0,
                                },
                            },
                        },
                    )
                except Exception as e:
                    logger.debug("[BROKER] llm.chat error", exc_info=True)
                    await send_event(
                        writer,
                        {
                            "id": request_id,
                            "event": "error",
                            "error": {"type": type(e).__name__, "message": str(e)},
                        },
                    )

        else:

            async def handle_broker_request(
                writer: asyncio.StreamWriter, req: dict[str, Any]
            ) -> None:
                raise RuntimeError(
                    "Broker requests are not expected in non-stdio transports"
                )  # pragma: no cover

        # Start container process
        process = await asyncio.create_subprocess_exec(
            *docker_cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        logger.debug("[SANDBOX] Spawned container process pid=%s", process.pid)
        asyncio.get_running_loop().call_later(
            ENV_FILE_REMOVAL_DELAY_SECONDS, remove_private_env_files, docker_cmd
        )

        stdout_task: Optional[asyncio.Task[None]] = None
        stderr_task: Optional[asyncio.Task[None]] = None
        wait_task: Optional[asyncio.Task[int]] = None

        try:
            assert process.stdin is not None
            assert process.stdout is not None
            assert process.stderr is not None

            # Send request as a single JSON line, then keep stdin open for broker responses.
            request_line = (request.to_json() + "\n").encode("utf-8")
            process.stdin.write(request_line)
            await process.stdin.drain()
            logger.debug("[SANDBOX] Sent ExecutionRequest bytes=%s", len(request_line))

            stdout_bytes = bytearray()
            result_future: asyncio.Future[ExecutionResult] = (
                asyncio.get_running_loop().create_future()
            )

            async def stdout_loop() -> None:
                in_result = False
                result_lines: list[str] = []

                while True:
                    raw = await process.stdout.readline()
                    if not raw:
                        return

                    stdout_bytes.extend(raw)
                    line = raw.decode("utf-8", errors="replace").rstrip("\n")

                    if not in_result:
                        if line == RESULT_START_MARKER:
                            in_result = True
                            result_lines = []
                        continue

                    if line == RESULT_END_MARKER:
                        json_str = "\n".join(result_lines).strip()
                        try:
                            parsed = ExecutionResult.from_json(json_str)
                        except Exception:
                            in_result = False
                            continue

                        if not result_future.done():
                            result_future.set_result(parsed)

                        in_result = False
                        continue

                    result_lines.append(line)

            async def stderr_loop() -> None:
                while True:
                    raw = await process.stderr.readline()
                    if not raw:
                        return
                    line = raw.decode("utf-8", errors="replace").rstrip("\n")
                    if stdio_request_prefix is not None and line.startswith(stdio_request_prefix):
                        payload = line[len(stdio_request_prefix) :]
                        try:
                            req_obj = json.loads(payload)
                        except json.JSONDecodeError:
                            logger.debug("[BROKER] Failed to decode stdio broker request JSON")
                            continue
                        if isinstance(req_obj, dict):
                            await handle_broker_request(process.stdin, req_obj)
                        continue

                    if line:
                        logger.info("[container] %s", line)

            stdout_task = asyncio.create_task(stdout_loop())
            stderr_task = asyncio.create_task(stderr_loop())
            wait_task = asyncio.create_task(process.wait())

            loop = asyncio.get_running_loop()
            deadline = loop.time() + timeout
            stdin_closed = False

            while True:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise asyncio.TimeoutError

                done, _pending = await asyncio.wait(
                    {wait_task, result_future},
                    timeout=remaining,
                    return_when=asyncio.FIRST_COMPLETED,
                )

                # Once we have a structured result, signal EOF to the container process.
                # Some runtimes (notably Docker Desktop attach mode) can keep the outer
                # process alive until stdin is closed.
                if result_future in done and not stdin_closed:
                    try:
                        process.stdin.close()
                        stdin_closed = True
                    except Exception as exc:
                        logger.debug("Failed to close container stdin after result: %s", exc)
                        stdin_closed = True

                if wait_task in done:
                    break

            if not stdin_closed:
                try:
                    process.stdin.close()
                except Exception as exc:
                    logger.debug("Failed to close container stdin during finalization: %s", exc)

            try:
                await asyncio.wait_for(stdout_task, timeout=5)
            except asyncio.TimeoutError:
                stdout_task.cancel()
                try:
                    await stdout_task
                except asyncio.CancelledError:
                    logger.debug("stdout task cancelled after timeout")
                except Exception as exc:
                    logger.debug("stdout task failed while cancelling: %s", exc)

            try:
                await asyncio.wait_for(stderr_task, timeout=5)
            except asyncio.TimeoutError:
                stderr_task.cancel()
                try:
                    await stderr_task
                except asyncio.CancelledError:
                    logger.debug("stderr task cancelled after timeout")
                except Exception as exc:
                    logger.debug("stderr task failed while cancelling: %s", exc)

            stdout = stdout_bytes.decode("utf-8", errors="replace")

            # Extract result from stdout
            if result_future.done():
                return result_future.result()

            result = extract_result_from_stdout(stdout)
            if result is not None:
                return result

            # No structured result found - check exit code
            if process.returncode == 0:
                # Success but no structured output - treat stdout as result
                return ExecutionResult.success(
                    result=stdout.strip() if stdout.strip() else None,
                )
            elif process.returncode == 137:
                # Exit code 137 = killed by OOM (128 + SIGKILL=9)
                return ExecutionResult.failure(
                    error=f"Container killed: out of memory (limit: {self.config.limits.memory})",
                    error_type="OutOfMemoryError",
                    exit_code=137,
                )
            elif process.returncode == 124:
                # Exit code 124 = timeout
                return ExecutionResult.failure(
                    error=f"Container killed: execution timeout ({self.config.timeout}s)",
                    error_type="TimeoutError",
                    exit_code=124,
                )
            else:
                # Failed without structured output
                return ExecutionResult.failure(
                    error=stdout.strip() or f"Container exited with code {process.returncode}",
                    exit_code=process.returncode or 1,
                )

        except asyncio.TimeoutError:
            # Kill the container
            try:
                try:
                    process.stdin.close()
                except Exception as exc:
                    logger.debug("Failed closing stdin before killing timed-out container: %s", exc)
                process.kill()
                await process.wait()
            except Exception as exc:
                logger.debug("Failed while terminating timed-out container: %s", exc)
            for task in (stdout_task, stderr_task, wait_task):
                if task is None:  # pragma: no cover
                    continue
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    logger.debug("Container stream task cancelled during timeout cleanup")
                except Exception as exc:
                    logger.debug("Container stream task error during timeout cleanup: %s", exc)
            raise

    def _handle_container_stderr(self, stderr: str) -> None:
        """
        Forward container stderr into the host log UX.

        - raw: pass through container stderr as-is (CloudWatch-friendly)
        - rich/terminal: parse container log lines and re-emit with host formatting
        """
        if not stderr:
            return

        fmt = str(self.config.env.get("TACTUS_LOG_FORMAT", "rich")).strip().lower()

        # Raw mode: avoid double timestamps by forwarding container stderr directly.
        if fmt == "raw":
            sys.stderr.write(stderr)
            sys.stderr.flush()
            return

        # Rich/terminal: parse our container log format and re-emit.
        current: Optional[Tuple[str, int, List[str]]] = None  # (logger_name, levelno, lines)

        def flush_current() -> None:
            nonlocal current
            if current is None:
                return
            logger_name, levelno, lines = current
            message = "\n".join(lines).rstrip("\n")
            logging.getLogger(logger_name).log(levelno, message)
            current = None

        for line in stderr.splitlines():
            m = _CONTAINER_LOG_RE.match(line)
            if m:
                flush_current()
                levelno = _LEVEL_MAP.get(m.group("level"), logging.INFO)
                current = (m.group("logger"), levelno, [m.group("message")])
                continue

            # Continuation heuristic: keep multi-line LogEvent context attached.
            if current is not None and (
                line == ""
                or line.startswith((" ", "\t"))
                or line.startswith("Context:")
                or line.startswith("{")
                or line.startswith("[")
            ):
                current[2].append(line)
                continue

            # Otherwise treat as standalone stderr (warnings/tracebacks/etc).
            flush_current()
            logging.getLogger("container.stderr").warning(line)

        flush_current()

    def run_sync(
        self,
        source: str,
        params: Optional[Dict[str, Any]] = None,
        source_file_path: Optional[str] = None,
        working_dir: Optional[Path] = None,
        format: str = "lua",
        event_handler: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> ExecutionResult:
        """
        Synchronous wrapper for run().

        For use in non-async contexts.
        """
        return asyncio.run(
            self.run(
                source=source,
                params=params,
                source_file_path=source_file_path,
                format=format,
                working_dir=working_dir,
                event_handler=event_handler,
            )
        )
