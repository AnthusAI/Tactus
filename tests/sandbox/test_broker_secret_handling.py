import logging
import stat
import sys
from pathlib import Path

from tactus.sandbox import container_runner as container_runner_module
from tactus.sandbox.config import SandboxConfig
from tactus.sandbox.container_runner import (
    ContainerRunner,
    redacted_command_text,
    remove_private_env_files,
    resolve_broker_bind_host,
)

SECRET = "super-secret-broker-token"


def build(tmp_path):
    return ContainerRunner(SandboxConfig())._build_docker_command(
        working_dir=tmp_path,
        extra_env={
            "TACTUS_BROKER_SOCKET": "tcp://host.docker.internal:1",
            "TACTUS_BROKER_TOKEN": SECRET,
        },
        execution_id="abc",
    )


def test_the_broker_token_is_not_in_the_docker_argv(tmp_path):
    command = build(tmp_path)
    try:
        assert not any(SECRET in argument for argument in command)
        env_file = Path(command[command.index("--env-file") + 1])
        assert SECRET in env_file.read_text()
        assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
        assert stat.S_IMODE(env_file.parent.stat().st_mode) == 0o700
        assert "TACTUS_BROKER_SOCKET=tcp://host.docker.internal:1" in command
    finally:
        remove_private_env_files(command)
    assert not env_file.exists()


def test_logged_commands_hide_secret_looking_values():
    text = redacted_command_text(["docker", "run", "--env", "OPENAI_API_KEY=abc", "--env", "A=b"])
    assert "abc" not in text and "A=b" in text


def test_the_default_bind_host_is_never_every_interface(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    assert resolve_broker_bind_host(None, "bridge") == "127.0.0.1"
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(
        container_runner_module, "discover_docker_bridge_gateway", lambda name: "172.17.0.1"
    )
    assert resolve_broker_bind_host(None, "bridge") == "172.17.0.1"


def test_a_failed_gateway_discovery_falls_back_to_loopback_with_a_warning(monkeypatch, caplog):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(
        container_runner_module, "discover_docker_bridge_gateway", lambda name: None
    )
    with caplog.at_level(logging.WARNING):
        assert resolve_broker_bind_host(None, "bridge") == "127.0.0.1"
    assert "Could not discover" in caplog.text


def test_an_explicit_bind_host_is_used_and_all_interfaces_warns(caplog):
    assert resolve_broker_bind_host("10.0.0.5", "bridge") == "10.0.0.5"
    with caplog.at_level(logging.WARNING):
        assert resolve_broker_bind_host("0.0.0.0", "bridge") == "0.0.0.0"
    assert "every interface" in caplog.text


def test_the_sandbox_config_default_bind_host_is_unset():
    assert SandboxConfig().broker_bind_host is None
