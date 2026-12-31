import logging
from pathlib import Path

import pytest

from tactus.core.config_manager import ConfigManager
from tactus.sandbox.config import (
    SandboxConfig,
    container_environment_name_is_allowed,
    reason_host_path_is_dangerous_to_mount,
)
from tactus.sandbox.container_runner import ContainerRunner, SandboxError


def build_command(runner, tmp_path, **overrides):
    return runner._build_docker_command(
        working_dir=tmp_path,
        mcp_servers_path=None,
        extra_env={"TACTUS_BROKER_SOCKET": "stdio"},
        execution_id="abc123",
        volume_base_dir=tmp_path,
        **overrides,
    )


@pytest.fixture
def home_directory(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    return home


@pytest.mark.parametrize(
    "host_path",
    ["/", "/etc", "/etc/ssh", "/var/lib/docker", "/usr/local", "/var/run/docker.sock", "/System"],
)
def test_system_paths_are_dangerous(host_path, home_directory):
    assert reason_host_path_is_dangerous_to_mount(Path(host_path))


def test_home_and_credential_directories_are_dangerous(home_directory):
    for relative in ("", ".ssh", ".aws/credentials", ".config/gcloud", ".tactus"):
        assert reason_host_path_is_dangerous_to_mount(home_directory / relative)
    assert reason_host_path_is_dangerous_to_mount(home_directory.parent)


def test_ordinary_project_folders_are_acceptable(home_directory, tmp_path):
    assert reason_host_path_is_dangerous_to_mount(home_directory / "projects" / "data") is None
    assert reason_host_path_is_dangerous_to_mount(tmp_path / "data") is None


@pytest.mark.parametrize(
    "volume", ["/:/host:rw", "/var/run/docker.sock:/var/run/docker.sock", "~:/home:rw"]
)
def test_dangerous_volume_is_refused_even_from_operator_config(volume, tmp_path, home_directory):
    runner = ContainerRunner(SandboxConfig(mount_current_dir=False, volumes=[volume]))

    with pytest.raises(SandboxError, match="allow_dangerous_mounts"):
        build_command(runner, tmp_path)


def test_dangerous_volume_allowed_with_operator_setting(tmp_path, home_directory):
    runner = ContainerRunner(
        SandboxConfig(
            mount_current_dir=False, volumes=["~/.ssh:/ssh:ro"], allow_dangerous_mounts=True
        )
    )

    assert f"{home_directory / '.ssh'}:/ssh:ro" in build_command(runner, tmp_path)


def test_each_mount_is_logged(tmp_path, caplog):
    data = tmp_path / "data"
    data.mkdir()
    runner = ContainerRunner(SandboxConfig(mount_current_dir=False, volumes=[f"{data}:/data:ro"]))

    with caplog.at_level(logging.INFO):
        build_command(runner, tmp_path)

    assert any(f"{data}:/data:ro" in record.getMessage() for record in caplog.records)


def test_default_workspace_mount_is_not_refused(tmp_path):
    runner = ContainerRunner(SandboxConfig())

    assert any(part.endswith(":/workspace:rw") for part in build_command(runner, tmp_path))


def test_named_volumes_pass_through(tmp_path):
    runner = ContainerRunner(SandboxConfig(mount_current_dir=False, volumes=["cache:/cache"]))

    assert "cache:/cache" in build_command(runner, tmp_path)


def test_sidecar_cannot_enable_dangerous_mounts_or_env(tmp_path, monkeypatch):
    project = tmp_path / "pkg"
    (project / ".git").mkdir(parents=True)
    procedure = project / "p.tac"
    procedure.write_text("-- p")
    (project / "p.tac.yml").write_text(
        "sandbox:\n  allow_dangerous_mounts: true\n  env_allow: [GITHUB_TOKEN]\n  dev_mode: true\n"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ConfigManager, "_get_user_config_paths", lambda self: [])
    monkeypatch.setattr(ConfigManager, "_get_system_config_paths", lambda self: [])

    assert "sandbox" not in ConfigManager().load_cascade(procedure)


def test_dev_mode_is_off_by_default():
    assert SandboxConfig().dev_mode is False


def test_dev_mode_environment_variable_opts_in(tmp_path, monkeypatch):
    monkeypatch.setenv("TACTUS_SANDBOX_DEV_MODE", "1")
    monkeypatch.setattr(ConfigManager, "_get_user_config_paths", lambda self: [])
    monkeypatch.setattr(ConfigManager, "_get_system_config_paths", lambda self: [])
    procedure = tmp_path / "p.tac"
    procedure.write_text("-- p")
    monkeypatch.chdir(tmp_path)

    assert ConfigManager().load_cascade(procedure)["sandbox"]["dev_mode"] is True


def test_no_source_is_mounted_without_dev_mode(tmp_path):
    runner = ContainerRunner(SandboxConfig(mount_current_dir=False))
    runner._find_tactus_source_dir = lambda: pytest.fail("should not search for sources")

    command = " ".join(build_command(runner, tmp_path))

    assert "/app/tactus" not in command
    assert "/app/biblicus" not in command


def test_dev_mode_mounts_only_package_source_directories(tmp_path, caplog):
    tactus_checkout = tmp_path / "Tactus"
    (tactus_checkout / "tactus").mkdir(parents=True)
    biblicus_checkout = tmp_path / "Biblicus"
    (biblicus_checkout / "src" / "biblicus").mkdir(parents=True)
    (biblicus_checkout / ".biblicus").mkdir()
    (biblicus_checkout / ".biblicus" / "config.yml").write_text("openai: {api_key: secret}")
    runner = ContainerRunner(SandboxConfig(mount_current_dir=False, dev_mode=True))
    runner._find_tactus_source_dir = lambda: tactus_checkout
    runner._find_biblicus_source_dir = lambda _tactus_dir=None: biblicus_checkout

    with caplog.at_level(logging.WARNING):
        command = build_command(runner, tmp_path)

    mounts = [command[index + 1] for index, part in enumerate(command) if part == "-v"]
    assert f"{tactus_checkout}/tactus:/app/tactus:ro" in mounts
    assert f"{biblicus_checkout}/src:/app/biblicus/src:ro" in mounts
    assert f"{biblicus_checkout}:/app/biblicus:ro" not in mounts
    assert not any(mount.startswith(f"{biblicus_checkout}:") for mount in mounts)
    assert any(
        "[DEV MODE]" in record.getMessage()
        and str(biblicus_checkout / "src") in record.getMessage()
        for record in caplog.records
    )
    assert "PYTHONPATH=/app/biblicus/src" in command


@pytest.mark.parametrize(
    "name",
    [
        "GEMINI_API_KEY",
        "OPENROUTER_API_KEY",
        "GITHUB_TOKEN",
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "TACTUS_SANDBOX_ENABLED",
        "HOME",
        "SSH_AUTH_SOCK",
    ],
)
def test_unlisted_environment_names_are_dropped(name, tmp_path, caplog):
    runner = ContainerRunner(SandboxConfig(mount_current_dir=False, env={name: "value"}))

    with caplog.at_level(logging.WARNING):
        command = build_command(runner, tmp_path)

    assert f"{name}=value" not in command
    assert any(name in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize(
    "name", ["LANG", "LC_ALL", "TZ", "PYTHONPATH", "PYTHONUNBUFFERED", "TACTUS_LOG_LEVEL"]
)
def test_runtime_environment_names_pass(name, tmp_path):
    runner = ContainerRunner(SandboxConfig(mount_current_dir=False, env={name: "v"}))

    assert f"{name}=v" in build_command(runner, tmp_path)


def test_operator_env_allow_extends_the_list(tmp_path):
    runner = ContainerRunner(
        SandboxConfig(
            mount_current_dir=False,
            env={"MY_SETTING": "x", "GITHUB_TOKEN": "t"},
            env_allow=["MY_SETTING"],
        )
    )

    command = build_command(runner, tmp_path)

    assert "MY_SETTING=x" in command
    assert "GITHUB_TOKEN=t" not in command


def test_environment_allow_list_helper():
    assert container_environment_name_is_allowed("LANG", [])
    assert not container_environment_name_is_allowed("GITHUB_TOKEN", [])
    assert container_environment_name_is_allowed("GITHUB_TOKEN", ["GITHUB_TOKEN"])


@pytest.mark.parametrize("name", ["GITHUB_TOKEN", "OPENAI_API_KEY", "DB_PASSWORD", "MY_SECRET"])
def test_run_refuses_to_pass_a_credential_named_variable_even_when_allowed(name, tmp_path):
    runner = ContainerRunner(
        SandboxConfig(mount_current_dir=False, env={name: "value"}, env_allow=[name])
    )

    with pytest.raises(SandboxError, match="gateway"):
        build_command(runner, tmp_path)


def test_credential_named_variable_that_is_not_allowed_is_still_dropped(tmp_path):
    runner = ContainerRunner(SandboxConfig(mount_current_dir=False, env={"GITHUB_TOKEN": "t"}))

    assert "GITHUB_TOKEN=t" not in build_command(runner, tmp_path)
