"""
Configuration Manager for Tactus.

Implements cascading configuration from multiple sources with clear priority ordering.
"""

from pathlib import Path
from copy import deepcopy
from dataclasses import dataclass, field
import logging
import os
from typing import Any, Optional
import yaml

from tactus.core import procedure_config_trust

logger = logging.getLogger(__name__)


@dataclass
class ConfigValue:
    """
    Represents a configuration value with source tracking metadata.

    This class wraps config values with information about where they came from
    and how they were overridden through the cascade system.
    """

    value: Any
    """The actual configuration value"""

    source: str
    """Source identifier (e.g., 'user:/path/to/config.yml', 'environment:OPENAI_API_KEY')"""

    source_type: str
    """Normalized source type: 'system', 'user', 'project', 'parent', 'local', 'sidecar', 'environment'"""

    path: str
    """Config path (e.g., 'aws.region', 'ide.theme')"""

    overridden_by: Optional[str] = None
    """If overridden, what source did the override? None if this is the final value."""

    override_chain: list[tuple[str, Any]] = field(default_factory=list)
    """History of overrides: [(source, value), ...] in chronological order"""

    is_env_override: bool = False
    """True if currently overridden by an environment variable"""

    original_env_var: Optional[str] = None
    """Original environment variable name if value came from env (e.g., 'OPENAI_API_KEY')"""

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "value": self.value,
            "source": self.source,
            "source_type": self.source_type,
            "path": self.path,
            "overridden_by": self.overridden_by,
            "override_chain": self.override_chain,
            "is_env_override": self.is_env_override,
            "original_env_var": self.original_env_var,
        }


class ConfigManager:
    """
    Manages configuration loading and merging from multiple sources.

    Priority order (highest to lowest):
    1. CLI arguments (handled by caller)
    2. Sidecar config (procedure.tac.yml)
    3. Environment variables
    4. Local directory config (.tactus/config.yml in procedure's directory)
    5. Parent directory configs (walk up to the project root)
    6. Project config (.tactus/config.yml in cwd)
    7. User config (~/.tactus/config.yml, or XDG config dir)
    8. System config (/etc/tactus/config.yml, etc.)

    The sidecar, local, parent and project configs ship with a procedure, so they
    are procedure-supplied: only harmless model settings are taken from them unless
    the operator opts in with `--trust-procedure-config` or
    `procedure_access.trust_procedure_config: true` in user or system configuration.
    """

    def __init__(self, trust_procedure_config: Optional[bool] = None):
        """Initialize configuration manager."""
        self.loaded_configs = []  # Track loaded configs for debugging
        self.env_var_mapping = {}  # Track which env var each config key came from
        self.explicit_trust_procedure_config = trust_procedure_config
        self.ignored_procedure_settings: list[procedure_config_trust.IgnoredProcedureSettings] = []

    def _load_operator_configs(self) -> list[tuple[str, dict[str, Any]]]:
        operator_sources: list[tuple[str, dict[str, Any]]] = []
        for system_path in self._get_system_config_paths():
            if system_path.exists():
                system_config = self._load_yaml_file(system_path)
                if system_config:
                    operator_sources.append((f"system:{system_path}", system_config))
        for user_path in self._get_user_config_paths():
            if user_path.exists():
                user_config = self._load_yaml_file(user_path)
                if user_config:
                    operator_sources.append((f"user:{user_path}", user_config))
        return operator_sources

    def procedure_config_is_trusted(
        self, operator_sources: list[tuple[str, dict[str, Any]]]
    ) -> bool:
        if self.explicit_trust_procedure_config is not None:
            return self.explicit_trust_procedure_config
        return procedure_config_trust.procedure_config_is_trusted(
            [config for _, config in operator_sources]
        )

    def _screen_procedure_supplied(
        self, source_label: str, config: dict[str, Any], trusted: bool
    ) -> dict[str, Any]:
        if trusted:
            return config
        accepted, ignored = procedure_config_trust.accepted_procedure_settings(config)
        if ignored:
            self.ignored_procedure_settings.append(
                procedure_config_trust.IgnoredProcedureSettings(source_label, ignored)
            )
            procedure_config_trust.record_ignored_procedure_settings(source_label, ignored)
        return accepted

    def load_cascade(self, procedure_path: Path) -> dict[str, Any]:
        """
        Load and merge all configuration sources in priority order.

        Priority order (lowest to highest):
        System → User → Project → Parent → Local → Environment → Sidecar → CLI

        Args:
            procedure_path: Path to the .tac procedure file

        Returns:
            Merged configuration dictionary
        """
        self.ignored_procedure_settings = []
        operator_sources = self._load_operator_configs()
        trusted = self.procedure_config_is_trusted(operator_sources)
        config_sources: list[tuple[str, dict[str, Any]]] = list(operator_sources)

        # Project config (.tactus/config.yml in cwd)
        root_config_path = Path.cwd() / ".tactus" / "config.yml"
        if root_config_path.exists():
            root_config = self._load_yaml_file(root_config_path)
            if root_config:
                root_config = self._screen_procedure_supplied(
                    str(root_config_path), root_config, trusted
                )
                config_sources.append(("root", root_config))

        # Parent directory configs (bounded walk up from the procedure directory)
        procedure_directory = procedure_path.parent.resolve()
        parent_config_paths = self._find_directory_configs(procedure_directory)
        for config_path in parent_config_paths:
            parent_config = self._load_yaml_file(config_path)
            if parent_config:
                parent_config = self._screen_procedure_supplied(
                    str(config_path), parent_config, trusted
                )
                config_sources.append((f"parent:{config_path}", parent_config))

        # Local directory config (.tactus/config.yml in procedure's directory)
        local_config_path = procedure_directory / ".tactus" / "config.yml"
        if local_config_path.exists() and local_config_path not in parent_config_paths:
            local_config = self._load_yaml_file(local_config_path)
            if local_config:
                local_config = self._screen_procedure_supplied(
                    str(local_config_path), local_config, trusted
                )
                config_sources.append(("local", local_config))

        # Environment variables (operator-controlled; override config files)
        environment_config = self._load_from_environment()
        if environment_config:
            config_sources.append(("environment", environment_config))

        # Sidecar config (highest priority, except CLI args)
        sidecar_path = self._find_sidecar_config(procedure_path)
        if sidecar_path:
            sidecar_config = self._load_yaml_file(sidecar_path)
            if sidecar_config:
                sidecar_config = self._screen_procedure_supplied(
                    str(sidecar_path), sidecar_config, trusted
                )
                config_sources.append(("sidecar", sidecar_config))

        # Store for debugging
        self.loaded_configs = config_sources

        # Merge all configs (later configs override earlier ones)
        merged = self._merge_configs([config for _, config in config_sources])

        logger.debug("Merged configuration from %s source(s)", len(config_sources))
        return merged

    def load_user_config(self) -> dict[str, Any]:
        """
        Load and merge user configuration files only.

        This is useful for host-side services (like the broker) that should
        not depend on project or procedure configs.

        Returns:
            Merged user configuration dictionary (empty if none found).
        """
        config_sources: list[tuple[str, dict[str, Any]]] = []

        for user_path in self._get_user_config_paths():
            if user_path.exists():
                user_config = self._load_yaml_file(user_path)
                if user_config:
                    config_sources.append((f"user:{user_path}", user_config))
                    logger.debug("Loaded user config: %s", user_path)

        self.loaded_configs = config_sources
        merged = self._merge_configs([config for _, config in config_sources])
        logger.debug("Merged user configuration from %s source(s)", len(config_sources))
        return merged

    def load_host_mcp_servers(self) -> dict[str, Any]:
        """
        Load host-side MCP server definitions from user config.

        Prefers the canonical `mcp_servers` key. Falls back to deprecated
        `broker_mcp_servers` if `mcp_servers` is not present.
        """
        user_config = self.load_user_config()
        if "mcp_servers" in user_config:
            mcp_servers = user_config.get("mcp_servers")
            return mcp_servers or {}

        legacy = user_config.get("broker_mcp_servers")
        if legacy:
            logger.warning(
                "Config key 'broker_mcp_servers' is deprecated; use 'mcp_servers' instead."
            )
            return legacy
        return {}

    def _find_sidecar_config(self, tac_path: Path) -> Optional[Path]:
        """
        Find sidecar configuration file for a .tac procedure.

        Search order:
        1. {procedure}.tac.yml (exact match with .tac extension)
        2. {procedure}.yml (without .tac)

        Args:
            tac_path: Path to the .tac file

        Returns:
            Path to sidecar config if found, None otherwise
        """
        # Try .tac.yml first (preferred)
        sidecar_with_tac = tac_path.parent / f"{tac_path.name}.yml"
        if sidecar_with_tac.exists():
            return sidecar_with_tac

        # Try .yml (replace .tac extension)
        if tac_path.suffix == ".tac":
            sidecar_without_tac = tac_path.with_suffix(".yml")
            if sidecar_without_tac.exists():
                return sidecar_without_tac

        return None

    def _find_directory_configs(self, start_path: Path) -> list[Path]:
        """
        Find `.tactus/config.yml` files from the procedure's folder up to the project root.

        The walk stops at the first folder holding a project marker (.git or
        pyproject.toml) and at the current folder (handled as the project config).
        Without a marker only the procedure's own folder is searched.

        Returns:
            List of config file paths (from the project root down to start_path)
        """
        cwd = Path.cwd().resolve()
        directories = procedure_config_trust.bounded_directories_for_procedure_config(
            start_path, cwd
        )
        configs = []
        for directory in directories:
            if directory == cwd:
                continue
            config_path = directory / ".tactus" / "config.yml"
            if config_path.exists():
                configs.append(config_path)
        return list(reversed(configs))

    def _load_yaml_file(self, path: Path) -> Optional[dict[str, Any]]:
        """
        Load YAML configuration file.

        Args:
            path: Path to YAML file

        Returns:
            Configuration dictionary or None if loading fails
        """
        try:
            with open(path, "r") as file_handle:
                loaded_config = yaml.safe_load(file_handle)
                return loaded_config if isinstance(loaded_config, dict) else {}
        except Exception as exception:
            logger.warning("Failed to load config from %s: %s", path, exception)
            return None

    def _load_from_environment(self) -> dict[str, Any]:
        """
        Load configuration from environment variables.

        Also populates self.env_var_mapping to track which env var each config key came from.

        Returns:
            Configuration dictionary from environment
        """
        config: dict[str, Any] = {}

        # Load known config keys from environment
        # NOTE: Keys must match the config file structure (nested under provider name)
        env_var_to_config_path = {
            "OPENAI_API_KEY": ("openai", "api_key"),
            "GOOGLE_API_KEY": ("google", "api_key"),
            "TYPESAFE_API_KEY": ("typesafe", "api_key"),
            "DEFAULT_DECISION_PROVIDER": "default_decision_provider",
            "DEFAULT_DECISION_MODEL": "default_decision_model",
            "AWS_ACCESS_KEY_ID": ("aws", "access_key_id"),
            "AWS_SECRET_ACCESS_KEY": ("aws", "secret_access_key"),
            "AWS_DEFAULT_REGION": ("aws", "default_region"),
            "AWS_PROFILE": ("aws", "profile"),
            "TOOL_PATHS": "tool_paths",
            "TACTUS_DEFAULT_PROVIDER": "default_provider",
            # Sandbox configuration
            "TACTUS_SANDBOX_ENABLED": ("sandbox", "enabled"),
            "TACTUS_SANDBOX_IMAGE": ("sandbox", "image"),
            "TACTUS_SANDBOX_DEV_MODE": ("sandbox", "dev_mode"),
            # Notification configuration
            "TACTUS_NOTIFICATIONS_ENABLED": ("notifications", "enabled"),
            "TACTUS_NOTIFICATIONS_CALLBACK_URL": ("notifications", "callback_base_url"),
            "TACTUS_HITL_SIGNING_SECRET": ("notifications", "signing_secret"),
            # Slack notification channel
            "SLACK_BOT_TOKEN": ("notifications", "channels", "slack", "token"),
            # Discord notification channel
            "DISCORD_BOT_TOKEN": ("notifications", "channels", "discord", "token"),
            # Teams notification channel
            "TEAMS_WEBHOOK_URL": ("notifications", "channels", "teams", "webhook_url"),
            # Control loop configuration
            "TACTUS_CONTROL_ENABLED": ("control", "enabled"),
            "TACTUS_CONTROL_CLI_ENABLED": ("control", "channels", "cli", "enabled"),
            # Tactus Cloud control channel
            "TACTUS_CLOUD_API_URL": ("control", "channels", "tactus_cloud", "api_url"),
            "TACTUS_CLOUD_TOKEN": ("control", "channels", "tactus_cloud", "token"),
            "TACTUS_CLOUD_WORKSPACE_ID": ("control", "channels", "tactus_cloud", "workspace_id"),
        }

        # Boolean env vars that need special parsing
        boolean_env_var_keys = {
            "TACTUS_SANDBOX_ENABLED",
            "TACTUS_SANDBOX_DEV_MODE",
            "TACTUS_NOTIFICATIONS_ENABLED",
            "TACTUS_CONTROL_ENABLED",
            "TACTUS_CONTROL_CLI_ENABLED",
        }

        for env_var_name, config_key in env_var_to_config_path.items():
            env_var_value = os.environ.get(env_var_name)
            if env_var_value:
                # Parse boolean values
                if env_var_name in boolean_env_var_keys:
                    env_var_value = env_var_value.lower() in ("true", "1", "yes", "on")

                if isinstance(config_key, tuple):
                    # Nested key - handle arbitrary depth
                    # e.g., ("aws", "access_key_id") -> config["aws"]["access_key_id"]
                    # e.g., ("notifications", "channels", "slack", "token")
                    current_container = config
                    for key in config_key[:-1]:
                        if key not in current_container:
                            current_container[key] = {}
                        current_container = current_container[key]
                    current_container[config_key[-1]] = env_var_value
                    # Track env var name for this nested key
                    config_path = ".".join(config_key)
                    self.env_var_mapping[config_path] = env_var_name
                elif config_key == "tool_paths":
                    # Parse JSON list
                    import json

                    try:
                        config[config_key] = json.loads(env_var_value)
                        self.env_var_mapping[config_key] = env_var_name
                    except json.JSONDecodeError:
                        logger.warning("Failed to parse TOOL_PATHS as JSON: %s", env_var_value)
                else:
                    config[config_key] = env_var_value
                    self.env_var_mapping[config_key] = env_var_name

        return config

    def _get_system_config_paths(self) -> list[Path]:
        """
        Return system-wide config locations (lowest precedence).

        These are optional; most users will rely on user-wide or project configs.
        """
        if os.name == "nt":
            program_data = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
            return [program_data / "tactus" / "config.yml"]

        return [
            Path("/etc/tactus/config.yml"),
            Path("/usr/local/etc/tactus/config.yml"),
        ]

    def _get_user_config_paths(self) -> list[Path]:
        """
        Return per-user config locations (lower precedence than project configs).

        Order is from lower to higher precedence so later configs override earlier ones.
        """
        paths: list[Path] = []

        xdg_home = os.environ.get("XDG_CONFIG_HOME")
        if xdg_home:
            paths.append(Path(xdg_home) / "tactus" / "config.yml")
        else:
            paths.append(Path.home() / ".config" / "tactus" / "config.yml")

        # Legacy / explicit location (documented by this project)
        paths.append(Path.home() / ".tactus" / "config.yml")

        # Deduplicate while preserving order
        seen = set()
        unique: list[Path] = []
        for p in paths:
            if p not in seen:
                unique.append(p)
                seen.add(p)
        return unique

    def _merge_configs(self, configs: list[dict[str, Any]]) -> dict[str, Any]:
        """
        Deep merge multiple configuration dictionaries.

        Later configs override earlier ones.
        Lists are extended (combined) by default.
        Dicts are deep merged.

        Args:
            configs: List of config dicts to merge (in priority order)

        Returns:
            Merged configuration dictionary
        """
        if not configs:
            return {}

        merged_config: dict[str, Any] = {}

        for config in configs:
            merged_config = self._deep_merge(merged_config, config)

        return merged_config

    def _deep_merge(self, base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
        """
        Deep merge two dictionaries.

        Args:
            base: Base dictionary
            override: Override dictionary (takes precedence)

        Returns:
            Merged dictionary
        """
        merged_result = deepcopy(base)

        for key, value in override.items():
            if key in merged_result:
                base_value = merged_result[key]

                # If both are dicts, deep merge
                if isinstance(base_value, dict) and isinstance(value, dict):
                    merged_result[key] = self._deep_merge(base_value, value)

                # If both are lists, extend (combine)
                elif isinstance(base_value, list) and isinstance(value, list):
                    # Combine lists, removing duplicates while preserving order
                    combined = base_value.copy()
                    for item in value:
                        if item not in combined:
                            combined.append(item)
                    merged_result[key] = combined

                # Otherwise, override takes precedence
                else:
                    merged_result[key] = deepcopy(value)
            else:
                merged_result[key] = deepcopy(value)

        return merged_result

    def _deep_merge_with_tracking(
        self,
        base: dict[str, Any],
        override: dict[str, Any],
        base_source: str,
        override_source: str,
        path_prefix: str = "",
        base_source_map: Optional[dict[str, ConfigValue]] = None,
    ) -> tuple[dict[str, Any], dict[str, ConfigValue]]:
        """
        Deep merge with source tracking at every level.

        This method performs the same merge logic as _deep_merge() but also
        tracks where each value came from and builds a complete override chain.

        Args:
            base: Base dictionary
            override: Override dictionary (takes precedence)
            base_source: Source identifier for base config
            override_source: Source identifier for override config
            path_prefix: Current path prefix for nested keys
            base_source_map: Existing source map from base (for nested merges)

        Returns:
            Tuple of (merged_dict, source_map)
            - merged_dict: The merged configuration
            - source_map: Dict mapping paths to ConfigValue objects
        """
        merged_result = deepcopy(base)
        source_map: dict[str, ConfigValue] = base_source_map.copy() if base_source_map else {}

        # Normalize source types
        base_source_type = base_source.split(":")[0] if ":" in base_source else base_source
        override_source_type = (
            override_source.split(":")[0] if ":" in override_source else override_source
        )

        for key, value in override.items():
            current_path = f"{path_prefix}.{key}" if path_prefix else key

            if key in merged_result:
                base_value = merged_result[key]

                # If both are dicts, deep merge recursively with tracking
                if isinstance(base_value, dict) and isinstance(value, dict):
                    # Get nested source map for base
                    nested_base_source_map = {
                        key_path: config_value
                        for key_path, config_value in source_map.items()
                        if key_path.startswith(current_path + ".")
                    }

                    # Ensure all base dict values are tracked before merge
                    # This handles cases where base dict has values that aren't yet tracked
                    # Use overwrite=False to preserve existing source info from earlier merges
                    self._track_nested_values(
                        base_value,
                        base_source,
                        base_source_type,
                        current_path,
                        nested_base_source_map,
                        overwrite=False,
                    )

                    merged_dict, nested_source_map = self._deep_merge_with_tracking(
                        base_value,
                        value,
                        base_source,
                        override_source,
                        current_path,
                        nested_base_source_map,
                    )
                    merged_result[key] = merged_dict

                    # Update source map with nested results
                    source_map.update(nested_source_map)

                    # Track the dict itself
                    if current_path in source_map:
                        # Build override chain
                        override_chain = source_map[current_path].override_chain.copy()
                        override_chain.append((override_source, value))
                    else:
                        override_chain = [
                            (base_source, base_value),
                            (override_source, value),
                        ]

                    # Get env var name if from environment
                    env_var_name = None
                    if override_source_type == "environment":
                        env_var_name = self.env_var_mapping.get(current_path)

                    source_map[current_path] = ConfigValue(
                        value=merged_dict,
                        source=override_source,
                        source_type=override_source_type,
                        path=current_path,
                        overridden_by=None,  # Final value
                        override_chain=override_chain,
                        is_env_override=(override_source_type == "environment"),
                        original_env_var=env_var_name,
                    )

                # If both are lists, extend (combine)
                elif isinstance(base_value, list) and isinstance(value, list):
                    # Combine lists, removing duplicates while preserving order
                    combined = base_value.copy()
                    for item in value:
                        if item not in combined:
                            combined.append(item)
                    merged_result[key] = combined

                    # Track list override
                    if current_path in source_map:
                        override_chain = source_map[current_path].override_chain.copy()
                        override_chain.append((override_source, value))
                    else:
                        override_chain = [
                            (base_source, base_value),
                            (override_source, value),
                        ]

                    # Get env var name if from environment
                    env_var_name = None
                    if override_source_type == "environment":
                        env_var_name = self.env_var_mapping.get(current_path)

                    source_map[current_path] = ConfigValue(
                        value=combined,
                        source=override_source,
                        source_type=override_source_type,
                        path=current_path,
                        overridden_by=None,
                        override_chain=override_chain,
                        is_env_override=(override_source_type == "environment"),
                        original_env_var=env_var_name,
                    )

                # Otherwise, override takes precedence
                else:
                    merged_result[key] = deepcopy(value)

                    # Track simple value override
                    if current_path in source_map:
                        override_chain = source_map[current_path].override_chain.copy()
                        override_chain.append((override_source, value))
                    else:
                        override_chain = [
                            (base_source, base_value),
                            (override_source, value),
                        ]

                    # Get env var name if from environment
                    env_var_name = None
                    if override_source_type == "environment":
                        env_var_name = self.env_var_mapping.get(current_path)

                    source_map[current_path] = ConfigValue(
                        value=value,
                        source=override_source,
                        source_type=override_source_type,
                        path=current_path,
                        overridden_by=None,
                        override_chain=override_chain,
                        is_env_override=(override_source_type == "environment"),
                        original_env_var=env_var_name,
                    )
            else:
                # New key, not an override
                merged_result[key] = deepcopy(value)

                # Get env var name if from environment
                env_var_name = None
                if override_source_type == "environment":
                    env_var_name = self.env_var_mapping.get(current_path)

                # Track as new value
                source_map[current_path] = ConfigValue(
                    value=value,
                    source=override_source,
                    source_type=override_source_type,
                    path=current_path,
                    overridden_by=None,
                    override_chain=[(override_source, value)],
                    is_env_override=(override_source_type == "environment"),
                    original_env_var=env_var_name,
                )

                # For nested dicts/lists in new keys, track their children
                if isinstance(value, dict):
                    self._track_nested_values(
                        value,
                        override_source,
                        override_source_type,
                        current_path,
                        source_map,
                    )

        return merged_result, source_map

    def _track_nested_values(
        self,
        obj: Any,
        source: str,
        source_type: str,
        path_prefix: str,
        source_map: dict[str, ConfigValue],
        overwrite: bool = True,
    ) -> None:
        """
        Recursively track nested values in dicts and lists.

        This is used to populate source_map for values that don't have overrides.

        Args:
            obj: The object to track values from
            source: Source identifier (e.g., "user:/path" or "environment")
            source_type: Normalized type (e.g., "user", "environment")
            path_prefix: Current path prefix for nested keys
            source_map: Dict to populate with ConfigValue entries
            overwrite: If False, won't overwrite existing source_map entries
        """
        if isinstance(obj, dict):
            for key, value in obj.items():
                current_path = f"{path_prefix}.{key}" if path_prefix else key

                # Skip if we shouldn't overwrite and already have source info
                if not overwrite and current_path in source_map:
                    # Still recurse for nested structures
                    if isinstance(value, (dict, list)):
                        self._track_nested_values(
                            value,
                            source,
                            source_type,
                            current_path,
                            source_map,
                            overwrite,
                        )
                    continue

                # For environment variables, look up the specific env var name
                env_var_name = None
                if source_type == "environment" and current_path in self.env_var_mapping:
                    env_var_name = self.env_var_mapping[current_path]
                    # Update source to include env var name
                    effective_source = f"environment:{env_var_name}"
                else:
                    effective_source = source

                source_map[current_path] = ConfigValue(
                    value=value,
                    source=effective_source,
                    source_type=source_type,
                    path=current_path,
                    overridden_by=None,
                    override_chain=[(effective_source, value)],
                    is_env_override=(source_type == "environment"),
                    original_env_var=env_var_name,
                )
                if isinstance(value, (dict, list)):
                    self._track_nested_values(
                        value,
                        source,
                        source_type,
                        current_path,
                        source_map,
                        overwrite,
                    )
        elif isinstance(obj, list):
            for i, item in enumerate(obj):
                current_path = f"{path_prefix}[{i}]"
                # Skip if we shouldn't overwrite and already have source info
                if not overwrite and current_path in source_map:
                    # Still recurse for nested structures
                    if isinstance(item, (dict, list)):
                        self._track_nested_values(
                            item,
                            source,
                            source_type,
                            current_path,
                            source_map,
                            overwrite,
                        )
                    continue

                source_map[current_path] = ConfigValue(
                    value=item,
                    source=source,
                    source_type=source_type,
                    path=current_path,
                    overridden_by=None,
                    override_chain=[(source, item)],
                    is_env_override=(source_type == "environment"),
                    original_env_var=None,  # List items don't have individual env vars
                )
                if isinstance(item, (dict, list)):
                    self._track_nested_values(
                        item,
                        source,
                        source_type,
                        current_path,
                        source_map,
                        overwrite,
                    )

    def _extract_env_var_name(self, source: str) -> Optional[str]:
        """
        Extract environment variable name from source string.

        Args:
            source: Source identifier like "environment:OPENAI_API_KEY"

        Returns:
            Environment variable name or None if not an env source
        """
        if source.startswith("environment:"):
            return source.split(":", 1)[1]
        return None

    def load_cascade_with_sources(
        self, procedure_path: Path
    ) -> tuple[dict[str, Any], dict[str, ConfigValue]]:
        """
        Load cascade and return both merged config and detailed source map.

        This is the enhanced version of load_cascade() that provides complete
        transparency into where each configuration value came from.

        Priority order (lowest to highest):
        System → User → Project → Parent → Local → Environment → Sidecar → CLI

        Args:
            procedure_path: Path to the .tac procedure file

        Returns:
            Tuple of (merged_config, source_map)
            - merged_config: Traditional flat merged config (backward compatible)
            - source_map: Dict mapping paths to ConfigValue objects with full metadata
        """
        self.ignored_procedure_settings = []
        operator_sources = self._load_operator_configs()
        trusted = self.procedure_config_is_trusted(operator_sources)
        config_sources: list[tuple[str, dict[str, Any]]] = list(operator_sources)

        # Project config (.tactus/config.yml in cwd)
        root_config_path = Path.cwd() / ".tactus" / "config.yml"
        if root_config_path.exists():
            root_config = self._load_yaml_file(root_config_path)
            if root_config:
                root_config = self._screen_procedure_supplied(
                    str(root_config_path), root_config, trusted
                )
                config_sources.append((f"project:{root_config_path}", root_config))

        # Parent directory configs (bounded walk up from the procedure directory)
        procedure_directory = procedure_path.parent.resolve()
        parent_config_paths = self._find_directory_configs(procedure_directory)
        for config_path in parent_config_paths:
            parent_config = self._load_yaml_file(config_path)
            if parent_config:
                parent_config = self._screen_procedure_supplied(
                    str(config_path), parent_config, trusted
                )
                config_sources.append((f"parent:{config_path}", parent_config))

        # Local directory config (.tactus/config.yml in procedure's directory)
        local_config_path = procedure_directory / ".tactus" / "config.yml"
        if (
            local_config_path.exists()
            and local_config_path not in [root_config_path] + parent_config_paths
        ):
            local_config = self._load_yaml_file(local_config_path)
            if local_config:
                local_config = self._screen_procedure_supplied(
                    str(local_config_path), local_config, trusted
                )
                config_sources.append((f"local:{local_config_path}", local_config))

        # Environment variables (operator-controlled; override config files)
        environment_config = self._load_from_environment()
        if environment_config:
            config_sources.append(("environment", environment_config))

        # Sidecar config (highest priority, except CLI args)
        sidecar_path = self._find_sidecar_config(procedure_path)
        if sidecar_path:
            sidecar_config = self._load_yaml_file(sidecar_path)
            if sidecar_config:
                sidecar_config = self._screen_procedure_supplied(
                    str(sidecar_path), sidecar_config, trusted
                )
                config_sources.append((f"sidecar:{sidecar_path}", sidecar_config))

        # Store for debugging
        self.loaded_configs = config_sources

        # Merge all configs with source tracking
        if not config_sources:
            return {}, {}

        # Start with first config
        first_source, first_config = config_sources[0]
        result = deepcopy(first_config)
        source_map: dict[str, ConfigValue] = {}

        # Track initial values
        self._track_nested_values(
            first_config,
            first_source,
            first_source.split(":")[0],
            "",
            source_map,
        )

        # Merge remaining configs with tracking
        for source, config in config_sources[1:]:
            result, source_map = self._deep_merge_with_tracking(
                result, config, "merged", source, "", source_map
            )

        logger.info(
            "Merged configuration from %s source(s) with full tracking",
            len(config_sources),
        )
        return result, source_map
