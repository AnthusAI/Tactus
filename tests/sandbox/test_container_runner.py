import asyncio
import logging
import sys
import textwrap
from pathlib import Path

import pytest

from tactus.broker.stdio import STDIO_TRANSPORT_VALUE
from tactus.sandbox.config import SandboxConfig
from tactus.sandbox import container_runner as container_runner_module
from tactus.sandbox.container_runner import ContainerRunner
from tactus.sandbox.protocol import ExecutionRequest, ExecutionResult, ExecutionStatus


def test_build_docker_command_defaults_to_no_network(tmp_path: Path) -> None:
    runner = ContainerRunner(SandboxConfig())

    cmd = runner._build_docker_command(
        working_dir=tmp_path,
        mcp_servers_path=None,
        extra_env={"TACTUS_BROKER_SOCKET": STDIO_TRANSPORT_VALUE},
        execution_id="abc123",
    )

    network_idx = cmd.index("--network")
    assert cmd[network_idx + 1] == "none"


def test_build_docker_command_allows_network_override(tmp_path: Path) -> None:
    runner = ContainerRunner(SandboxConfig(network="bridge", network_mode="bridge"))

    cmd = runner._build_docker_command(
        working_dir=tmp_path,
        mcp_servers_path=None,
        extra_env={"TACTUS_BROKER_SOCKET": STDIO_TRANSPORT_VALUE},
        execution_id="abc123",
    )

    network_idx = cmd.index("--network")
    assert cmd[network_idx + 1] == "bridge"


def test_build_docker_command_filters_secret_env_vars(tmp_path: Path) -> None:
    runner = ContainerRunner(
        SandboxConfig(
            env={
                "OPENAI_API_KEY": "sk-test-should-not-leak",
                "LANG": "C.UTF-8",
            }
        )
    )

    cmd = runner._build_docker_command(
        working_dir=tmp_path,
        mcp_servers_path=None,
        extra_env={"TACTUS_BROKER_SOCKET": STDIO_TRANSPORT_VALUE},
        execution_id="abc123",
    )

    assert "LANG=C.UTF-8" in cmd
    assert "OPENAI_API_KEY=sk-test-should-not-leak" not in cmd


@pytest.mark.asyncio
async def test_run_copies_source_directory_contents(tmp_path: Path, monkeypatch) -> None:
    source_dir = tmp_path / "src"
    source_dir.mkdir()
    source_file = source_dir / "main.tac"
    source_file.write_text("return {}")
    (source_dir / "notes.txt").write_text("hello")
    subdir = source_dir / "data"
    subdir.mkdir()
    (subdir / "values.txt").write_text("ok")

    config = SandboxConfig(mount_current_dir=False)
    runner = ContainerRunner(config)
    observed = {}

    def fake_build_docker_command(*_args, **kwargs):
        working_dir = kwargs["working_dir"]
        observed["working_dir"] = working_dir
        assert (working_dir / "notes.txt").exists()
        assert (working_dir / "data" / "values.txt").exists()
        return ["docker"]

    async def fake_run_container(*_args, **_kwargs):
        return ExecutionResult.success(result="ok")

    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda **_kwargs: None)
    monkeypatch.setattr(runner, "_build_docker_command", fake_build_docker_command)
    monkeypatch.setattr(runner, "_run_container", fake_run_container)

    result = await runner.run(source="return {}", source_file_path=str(source_file))

    assert result.status == ExecutionStatus.SUCCESS
    assert observed["working_dir"] is not None
    assert not observed["working_dir"].exists()


@pytest.mark.asyncio
async def test_run_container_closes_stdin_after_result() -> None:
    runner = ContainerRunner(SandboxConfig())

    request = ExecutionRequest(
        source="Procedure { function() return { ok = true } end }",
        params={},
        execution_id="abc123",
        source_file_path=None,
        format="lua",
    )

    script = textwrap.dedent("""
        import sys
        from tactus.sandbox.protocol import ExecutionResult, RESULT_START_MARKER, RESULT_END_MARKER

        sys.stdin.readline()

        result = ExecutionResult.success(result={"ok": True})
        sys.stdout.write(f"{RESULT_START_MARKER}\\n{result.to_json()}\\n{RESULT_END_MARKER}\\n")
        sys.stdout.flush()

        # Keep the process alive until stdin is closed to simulate Docker attach behavior.
        while sys.stdin.readline():
            pass
        """).strip()

    result = await runner._run_container(
        docker_cmd=[sys.executable, "-c", script],
        request=request,
        timeout=10,
    )

    assert result.status.value == "success"
    assert result.result == {"ok": True}


def test_default_volume_current_dir_included(tmp_path: Path) -> None:
    """Verify current directory mount is included by default."""
    runner = ContainerRunner(SandboxConfig(mount_current_dir=True))

    cmd = runner._build_docker_command(
        working_dir=tmp_path,
        mcp_servers_path=None,
        extra_env={"TACTUS_BROKER_SOCKET": STDIO_TRANSPORT_VALUE},
        execution_id="abc123",
    )

    # Find all -v flags and check that current dir is mounted
    volume_mounts = []
    for i, arg in enumerate(cmd):
        if arg == "-v":
            volume_mounts.append(cmd[i + 1])

    # Should have at least the working_dir mount and the default current dir mount
    assert any(":/workspace" in v for v in volume_mounts)
    # Check that the volumes config field has the default mount
    assert ".:/workspace:rw" in runner.config.volumes


def test_disable_default_current_dir_mount(tmp_path: Path) -> None:
    """Verify current directory mount can be disabled."""
    runner = ContainerRunner(SandboxConfig(mount_current_dir=False))

    # Check that the volumes config field does NOT have the default mount
    assert ".:/workspace:rw" not in runner.config.volumes


def test_user_volumes_supplement_defaults(tmp_path: Path) -> None:
    """Verify user volumes work with default mount."""
    runner = ContainerRunner(SandboxConfig(mount_current_dir=True, volumes=["./custom:/custom:ro"]))

    cmd = runner._build_docker_command(
        working_dir=tmp_path,
        mcp_servers_path=None,
        extra_env={"TACTUS_BROKER_SOCKET": STDIO_TRANSPORT_VALUE},
        execution_id="abc123",
        volume_base_dir=tmp_path,
    )

    # Find all -v flags
    volume_mounts = []
    for i, arg in enumerate(cmd):
        if arg == "-v":
            volume_mounts.append(cmd[i + 1])

    # Should have both default and custom volumes
    assert ".:/workspace:rw" in runner.config.volumes
    assert "./custom:/custom:ro" in runner.config.volumes
    # The custom mount should be in the docker command (after normalization)
    assert any("/custom" in v for v in volume_mounts)


def test_config_volumes_added_to_list() -> None:
    """Verify that the default volume is added during config initialization."""
    # Default behavior - should add current dir mount
    config = SandboxConfig()
    assert ".:/workspace:rw" in config.volumes

    # Disabled - should not add current dir mount
    config_disabled = SandboxConfig(mount_current_dir=False)
    assert ".:/workspace:rw" not in config_disabled.volumes

    # With custom volumes - should have both
    config_custom = SandboxConfig(volumes=["./data:/data:ro"])
    assert ".:/workspace:rw" in config_custom.volumes
    assert "./data:/data:ro" in config_custom.volumes


def test_normalize_volume_spec_relative_and_named(tmp_path: Path) -> None:
    runner = ContainerRunner(SandboxConfig())
    normalized = runner._normalize_volume_spec("./data:/data:ro", base_dir=tmp_path)
    assert normalized.startswith(str(tmp_path))
    assert normalized.endswith(":/data:ro")

    unchanged = runner._normalize_volume_spec("named_volume:/data:ro", base_dir=tmp_path)
    assert unchanged == "named_volume:/data:ro"


def test_find_tactus_source_dir_env_and_cwd(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    (repo / "tactus").mkdir(parents=True)
    (repo / "pyproject.toml").write_text("x")

    monkeypatch.setattr(container_runner_module.os, "environ", {"TACTUS_DEV_PATH": str(Path.cwd())})
    runner = ContainerRunner(SandboxConfig(dev_mode=True))
    assert runner._find_tactus_source_dir() == Path.cwd()

    fake_module_root = tmp_path / "module_root"
    (fake_module_root / "tactus").mkdir(parents=True)
    import tactus

    monkeypatch.setattr(tactus, "__file__", str(fake_module_root / "tactus" / "__init__.py"))
    monkeypatch.setattr(container_runner_module.os, "environ", {})
    monkeypatch.chdir(repo)
    assert runner._find_tactus_source_dir() == repo


def test_build_docker_command_dev_mode_mount(tmp_path: Path, monkeypatch) -> None:
    runner = ContainerRunner(SandboxConfig(dev_mode=True))
    monkeypatch.setattr(runner, "_find_tactus_source_dir", lambda: tmp_path)

    cmd = runner._build_docker_command(
        working_dir=tmp_path,
        mcp_servers_path=None,
        extra_env={"TACTUS_BROKER_SOCKET": STDIO_TRANSPORT_VALUE},
        execution_id="abc123",
    )

    assert f"{tmp_path}/tactus:/app/tactus:ro" in cmd


def test_build_docker_command_dev_mode_warns_when_missing_source(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    runner = ContainerRunner(SandboxConfig(dev_mode=True))
    monkeypatch.setattr(runner, "_find_tactus_source_dir", lambda: None)

    with caplog.at_level("WARNING"):
        cmd = runner._build_docker_command(
            working_dir=tmp_path,
            mcp_servers_path=None,
            extra_env={"TACTUS_BROKER_SOCKET": STDIO_TRANSPORT_VALUE},
            execution_id="abc123",
        )

    assert cmd
    assert any("DEV MODE" in record.message for record in caplog.records)


def test_build_docker_command_skips_dev_mode_mount_when_disabled(tmp_path: Path) -> None:
    runner = ContainerRunner(SandboxConfig(dev_mode=False))

    cmd = runner._build_docker_command(
        working_dir=tmp_path,
        mcp_servers_path=None,
        extra_env={"TACTUS_BROKER_SOCKET": STDIO_TRANSPORT_VALUE},
        execution_id="abc123",
    )

    assert f"{tmp_path}/tactus:/app/tactus:ro" not in cmd


def test_ensure_sandbox_up_to_date_skips_for_ide(monkeypatch) -> None:
    runner = ContainerRunner(SandboxConfig())
    called = {}

    def fail_if_called(*args, **kwargs):
        called["hit"] = True

    monkeypatch.setattr(runner.docker_manager, "needs_rebuild", fail_if_called)
    runner._ensure_sandbox_up_to_date(skip_for_ide=True)
    assert called == {}


def test_ensure_sandbox_up_to_date_disabled_env(monkeypatch) -> None:
    runner = ContainerRunner(SandboxConfig())
    monkeypatch.setenv("TACTUS_AUTO_REBUILD_SANDBOX", "false")

    called = {}

    def fail_if_called(*args, **kwargs):
        called["hit"] = True

    monkeypatch.setattr(runner.docker_manager, "needs_rebuild", fail_if_called)
    runner._ensure_sandbox_up_to_date()
    assert called == {}


@pytest.mark.asyncio
async def test_run_tcp_requires_network(monkeypatch, tmp_path: Path) -> None:
    runner = ContainerRunner(
        SandboxConfig(broker_transport="tcp", network="none", network_mode="bridge")
    )

    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda **_kwargs: None)

    result = await runner.run(source="Procedure { function() end }")

    assert result.status.value == "error"
    assert result.error_type == "SandboxError"
    assert "requires container networking" in result.error


@pytest.mark.asyncio
async def test_run_tls_requires_cert_files(monkeypatch, tmp_path: Path) -> None:
    runner = ContainerRunner(
        SandboxConfig(broker_transport="tls", network="bridge", network_mode="bridge")
    )

    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda **_kwargs: None)

    result = await runner.run(source="Procedure { function() end }")

    assert result.status.value == "error"
    assert result.error_type == "SandboxError"
    assert "requires sandbox.broker_tls_cert_file" in result.error


@pytest.mark.asyncio
async def test_run_tcp_missing_bound_port(monkeypatch) -> None:
    runner = ContainerRunner(
        SandboxConfig(broker_transport="tcp", network="bridge", network_mode="bridge")
    )

    class FakeServer:
        def __init__(self, *args, **kwargs):
            self.bound_port = None

        async def start(self):
            return None

        async def serve(self):
            return None

        async def aclose(self):
            return None

    monkeypatch.setattr("tactus.broker.server.TcpBrokerServer", FakeServer)
    monkeypatch.setattr("tactus.broker.server.OpenAIChatBackend", lambda api_key=None: object())
    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda **_kwargs: None)
    monkeypatch.setattr(runner, "_build_docker_command", lambda **_kwargs: ["docker"])

    result = await runner.run(source="Procedure { function() end }")

    assert result.status.value == "error"
    assert result.error_type == "SandboxError"
    assert "Failed to determine TCP broker listen port" in result.error


@pytest.mark.asyncio
async def test_run_tcp_broker_serve_error_is_ignored(monkeypatch) -> None:
    runner = ContainerRunner(
        SandboxConfig(broker_transport="tcp", network="bridge", network_mode="bridge")
    )

    class FakeServer:
        def __init__(self, *args, **kwargs):
            self.bound_port = 1234
            self.closed = False

        async def start(self):
            return None

        async def serve(self):
            raise RuntimeError("boom")

        async def aclose(self):
            self.closed = True

    fake_server = FakeServer()

    monkeypatch.setattr("tactus.broker.server.TcpBrokerServer", lambda *args, **kwargs: fake_server)
    monkeypatch.setattr("tactus.broker.server.OpenAIChatBackend", lambda api_key=None: object())
    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda **_kwargs: None)
    monkeypatch.setattr(runner, "_build_docker_command", lambda **_kwargs: ["docker"])

    async def fake_run_container(*_args, **_kwargs):
        await asyncio.sleep(0)
        return ExecutionResult.success(result={"ok": True})

    monkeypatch.setattr(runner, "_run_container", fake_run_container)

    result = await runner.run(source="Procedure { function() end }")

    assert result.status.value == "success"
    assert fake_server.closed is True


@pytest.mark.asyncio
async def test_run_tcp_passes_openai_key(monkeypatch) -> None:
    runner = ContainerRunner(
        SandboxConfig(broker_transport="tcp", network="bridge", network_mode="bridge")
    )

    captured = {}

    class FakeServer:
        def __init__(self, *args, **kwargs):
            self.bound_port = 4321

        async def start(self):
            return None

        async def serve(self):
            return None

        async def aclose(self):
            return None

    def fake_openai_backend(api_key=None):
        captured["api_key"] = api_key
        return object()

    async def fake_run_container(*_args, **_kwargs):
        return ExecutionResult.success(result={"ok": True})

    monkeypatch.setattr("tactus.broker.server.TcpBrokerServer", FakeServer)
    monkeypatch.setattr("tactus.broker.server.OpenAIChatBackend", fake_openai_backend)
    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda **_kwargs: None)
    monkeypatch.setattr(runner, "_build_docker_command", lambda **_kwargs: ["docker"])
    monkeypatch.setattr(runner, "_run_container", fake_run_container)

    result = await runner.run(
        source="Procedure { function() end }",
        llm_backend_config={"openai_api_key": "sk-openai"},
    )

    assert result.status.value == "success"
    assert captured["api_key"] == "sk-openai"


@pytest.mark.asyncio
async def test_run_stdio_sets_broker_env(monkeypatch) -> None:
    runner = ContainerRunner(
        SandboxConfig(broker_transport="stdio", network="bridge", network_mode="bridge")
    )

    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda **_kwargs: None)

    captured = {}

    def fake_build_docker_command(*_args, **kwargs):
        captured["extra_env"] = kwargs.get("extra_env")
        return ["docker"]

    async def fake_run_container(*_args, **_kwargs):
        return ExecutionResult.success(result={"ok": True})

    monkeypatch.setattr(runner, "_build_docker_command", fake_build_docker_command)
    monkeypatch.setattr(runner, "_run_container", fake_run_container)

    result = await runner.run(source="Procedure { function() end }")

    assert result.status.value == "success"
    assert "TACTUS_BROKER_SOCKET" in captured["extra_env"]


@pytest.mark.asyncio
async def test_run_copies_source_dir_into_temp_workspace(monkeypatch, tmp_path: Path) -> None:
    runner = ContainerRunner(SandboxConfig(mount_current_dir=False))

    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "procedure.tac").write_text("main = Procedure { function() end }")
    (src_dir / "data.txt").write_text("data")
    (src_dir / ".hidden").mkdir()
    (src_dir / ".hidden" / "secret.txt").write_text("secret")
    (src_dir / "subdir").mkdir()
    (src_dir / "subdir" / "nested.txt").write_text("nested")

    temp_dir = tmp_path / "workspace"
    temp_dir.mkdir()

    async def fake_run_container(_cmd, _request, **_kwargs):
        assert (temp_dir / "procedure.tac").exists()
        assert (temp_dir / "data.txt").exists()
        assert (temp_dir / "subdir" / "nested.txt").exists()
        assert not (temp_dir / ".hidden").exists()
        return ExecutionResult.success(result={"ok": True})

    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda **_kwargs: None)
    monkeypatch.setattr(container_runner_module.tempfile, "mkdtemp", lambda prefix: str(temp_dir))
    monkeypatch.setattr(runner, "_build_docker_command", lambda **_kwargs: ["docker"])
    monkeypatch.setattr(runner, "_run_container", fake_run_container)

    result = await runner.run(
        source="main = Procedure { function() end }",
        source_file_path=str(src_dir / "procedure.tac"),
    )

    assert result.status.value == "success"


@pytest.mark.asyncio
async def test_run_handles_volume_base_dir_resolve_error(monkeypatch, tmp_path: Path) -> None:
    runner = ContainerRunner(SandboxConfig(mount_current_dir=False))

    source_file = tmp_path / "proc" / "procedure.tac"
    source_file.parent.mkdir()
    source_file.write_text("main = Procedure { function() end }")

    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda **_kwargs: None)

    captured = {}

    def fake_build_docker_command(*_args, **kwargs):
        captured["volume_base_dir"] = kwargs.get("volume_base_dir")
        return ["docker"]

    async def fake_run_container(*_args, **_kwargs):
        return ExecutionResult.success(result={"ok": True})

    original_resolve = container_runner_module.Path.resolve

    def fake_resolve(self, *args, **kwargs):
        if self == source_file:
            raise RuntimeError("boom")
        return original_resolve(self, *args, **kwargs)

    monkeypatch.setattr(container_runner_module.Path, "resolve", fake_resolve)
    monkeypatch.setattr(runner, "_build_docker_command", fake_build_docker_command)
    monkeypatch.setattr(runner, "_run_container", fake_run_container)

    result = await runner.run(
        source="main = Procedure { function() end }",
        source_file_path=str(source_file),
    )

    assert result.status.value == "success"
    assert captured["volume_base_dir"] is None


@pytest.mark.asyncio
async def test_run_skips_copy_when_source_dir_missing(monkeypatch, tmp_path: Path) -> None:
    runner = ContainerRunner(SandboxConfig(mount_current_dir=False))

    missing_file = tmp_path / "missing" / "procedure.tac"
    temp_dir = tmp_path / "workspace"
    temp_dir.mkdir()

    async def fake_run_container(_cmd, _request, **_kwargs):
        assert not list(temp_dir.iterdir())
        return ExecutionResult.success(result={"ok": True})

    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda **_kwargs: None)
    monkeypatch.setattr(container_runner_module.tempfile, "mkdtemp", lambda prefix: str(temp_dir))
    monkeypatch.setattr(runner, "_build_docker_command", lambda **_kwargs: ["docker"])
    monkeypatch.setattr(runner, "_run_container", fake_run_container)

    result = await runner.run(
        source="main = Procedure { function() end }",
        source_file_path=str(missing_file),
    )

    assert result.status.value == "success"


def test_ensure_sandbox_up_to_date_rebuild_success(monkeypatch, tmp_path: Path) -> None:
    runner = ContainerRunner(SandboxConfig())
    monkeypatch.setenv("TACTUS_AUTO_REBUILD_SANDBOX", "true")

    monkeypatch.setattr(
        "tactus.sandbox.container_runner.resolve_dockerfile_path",
        lambda root: (tmp_path / "Dockerfile", "source"),
    )
    monkeypatch.setattr(
        "tactus.sandbox.container_runner.calculate_source_hash", lambda root: "hash"
    )
    monkeypatch.setattr("tactus.sandbox.container_runner.Path", Path)
    monkeypatch.setattr(
        "tactus.sandbox.container_runner.__file__",
        str(tmp_path / "tactus" / "sandbox" / "container_runner.py"),
    )
    monkeypatch.setattr(runner.docker_manager, "needs_rebuild", lambda version, current_hash: True)
    monkeypatch.setattr(runner.docker_manager, "build_image", lambda **kwargs: (True, "ok"))

    runner._ensure_sandbox_up_to_date()


def test_ensure_sandbox_up_to_date_rebuild_failure(monkeypatch, tmp_path: Path) -> None:
    runner = ContainerRunner(SandboxConfig())
    monkeypatch.setenv("TACTUS_AUTO_REBUILD_SANDBOX", "true")

    monkeypatch.setattr(
        "tactus.sandbox.container_runner.resolve_dockerfile_path",
        lambda root: (tmp_path / "Dockerfile", "source"),
    )
    monkeypatch.setattr(
        "tactus.sandbox.container_runner.calculate_source_hash", lambda root: "hash"
    )
    monkeypatch.setattr("tactus.sandbox.container_runner.Path", Path)
    monkeypatch.setattr(
        "tactus.sandbox.container_runner.__file__",
        str(tmp_path / "tactus" / "sandbox" / "container_runner.py"),
    )
    monkeypatch.setattr(runner.docker_manager, "needs_rebuild", lambda version, current_hash: True)
    monkeypatch.setattr(runner.docker_manager, "build_image", lambda **kwargs: (False, "nope"))

    with pytest.raises(RuntimeError):
        runner._ensure_sandbox_up_to_date()


@pytest.mark.asyncio
async def test_run_rejects_tcp_without_network(tmp_path: Path, monkeypatch) -> None:
    runner = ContainerRunner(
        SandboxConfig(network="none", network_mode="bridge", broker_transport="tcp")
    )
    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda *args, **kwargs: None)

    result = await runner.run(source="main", working_dir=tmp_path)
    assert result.status.value == "error"
    assert "broker_transport requires container networking" in (result.error or "")


@pytest.mark.asyncio
async def test_run_rejects_unknown_broker_transport(tmp_path: Path, monkeypatch) -> None:
    runner = ContainerRunner(SandboxConfig(broker_transport="weird", network_mode="bridge"))
    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda *args, **kwargs: None)

    result = await runner.run(source="main", working_dir=tmp_path)
    assert result.status.value == "error"
    assert "Unsupported sandbox.broker_transport" in (result.error or "")


@pytest.mark.asyncio
async def test_run_returns_execution_result(tmp_path: Path, monkeypatch) -> None:
    runner = ContainerRunner(SandboxConfig())
    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda *args, **kwargs: None)

    async def fake_run_container(*args, **kwargs):
        return ExecutionResult.success(result={"ok": True})

    monkeypatch.setattr(runner, "_run_container", fake_run_container)
    result = await runner.run(source="main", working_dir=tmp_path)

    assert result.status.value == "success"
    assert result.result == {"ok": True}
    assert result.duration_seconds >= 0


@pytest.mark.asyncio
async def test_run_returns_timeout_result(monkeypatch):
    runner = ContainerRunner(SandboxConfig())

    async def raise_timeout(*_args, **_kwargs):
        raise asyncio.TimeoutError

    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda **_kwargs: None)
    monkeypatch.setattr(runner, "_run_container", raise_timeout)

    result = await runner.run(source="main = Procedure { function() end }")

    assert result.status.value == "timeout"


@pytest.mark.asyncio
async def test_run_returns_failure_on_exception(monkeypatch):
    runner = ContainerRunner(SandboxConfig())

    async def raise_error(*_args, **_kwargs):
        raise ValueError("boom")

    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda **_kwargs: None)
    monkeypatch.setattr(runner, "_run_container", raise_error)

    result = await runner.run(source="main = Procedure { function() end }")

    assert result.status.value == "error"
    assert result.error_type == "ValueError"


@pytest.mark.asyncio
async def test_run_tcp_broker_missing_bound_port(monkeypatch):
    runner = ContainerRunner(
        SandboxConfig(broker_transport="tcp", network="bridge", network_mode="bridge")
    )

    class FakeServer:
        bound_port = None

        def __init__(self, *args, **kwargs):
            pass

        async def start(self):
            return None

        async def aclose(self):
            return None

    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda **_kwargs: None)
    monkeypatch.setattr("tactus.broker.server.TcpBrokerServer", FakeServer)
    monkeypatch.setattr("tactus.broker.server.OpenAIChatBackend", lambda api_key=None: object())

    result = await runner.run(source="main = Procedure { function() end }")

    assert result.status.value == "error"
    assert result.error_type == "SandboxError"
    assert "Failed to determine TCP broker listen port" in result.error


@pytest.mark.asyncio
async def test_run_tcp_broker_executes_and_closes(monkeypatch):
    runner = ContainerRunner(
        SandboxConfig(broker_transport="tcp", network="bridge", network_mode="bridge")
    )
    calls = {"close": 0, "serve": 0}

    class FakeServer:
        bound_port = 5555

        def __init__(self, *args, **kwargs):
            pass

        async def start(self):
            return None

        async def serve(self):
            calls["serve"] += 1
            raise RuntimeError("serve failed")

        async def aclose(self):
            calls["close"] += 1

    async def fake_run_container(*_args, **_kwargs):
        return ExecutionResult.success(result={"ok": True})

    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda **_kwargs: None)
    monkeypatch.setattr("tactus.broker.server.TcpBrokerServer", FakeServer)
    monkeypatch.setattr("tactus.broker.server.OpenAIChatBackend", lambda api_key=None: object())
    monkeypatch.setattr(runner, "_run_container", fake_run_container)

    result = await runner.run(source="main = Procedure { function() end }")

    assert result.status.value == "success"
    assert calls["close"] == 1


@pytest.mark.asyncio
async def test_run_tls_with_certificates(monkeypatch, tmp_path: Path):
    cert_path = tmp_path / "cert.pem"
    key_path = tmp_path / "key.pem"
    cert_path.write_text("cert")
    key_path.write_text("key")

    runner = ContainerRunner(
        SandboxConfig(
            broker_transport="tls",
            network="bridge",
            network_mode="bridge",
            broker_tls_cert_file=str(cert_path),
            broker_tls_key_file=str(key_path),
        )
    )

    class FakeServer:
        bound_port = 5555

        def __init__(self, *args, **kwargs):
            pass

        async def start(self):
            return None

        async def serve(self):
            await asyncio.sleep(0)

        async def aclose(self):
            raise RuntimeError("close failed")

    async def fake_run_container(*_args, **_kwargs):
        return ExecutionResult.success(result={"ok": True})

    class FakeSSLContext:
        def __init__(self, *_args, **_kwargs):
            self.loaded = False

        def load_cert_chain(self, certfile=None, keyfile=None):
            self.loaded = True

    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda **_kwargs: None)
    monkeypatch.setattr("tactus.broker.server.TcpBrokerServer", FakeServer)
    monkeypatch.setattr("tactus.broker.server.OpenAIChatBackend", lambda api_key=None: object())
    monkeypatch.setattr("ssl.SSLContext", lambda *_args, **_kwargs: FakeSSLContext())
    monkeypatch.setattr(runner, "_run_container", fake_run_container)

    result = await runner.run(source="main = Procedure { function() end }")

    assert result.status.value == "success"


@pytest.mark.asyncio
async def test_run_cleans_up_temp_dir_failure(monkeypatch, tmp_path: Path):
    runner = ContainerRunner(SandboxConfig())

    temp_dir = tmp_path / "workspace"
    temp_dir.mkdir()

    async def fake_run_container(*_args, **_kwargs):
        return ExecutionResult.success(result={"ok": True})

    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda **_kwargs: None)
    monkeypatch.setattr(container_runner_module.tempfile, "mkdtemp", lambda prefix: str(temp_dir))
    monkeypatch.setattr(runner, "_build_docker_command", lambda **_kwargs: ["docker"])
    monkeypatch.setattr(runner, "_run_container", fake_run_container)
    monkeypatch.setattr(
        container_runner_module.shutil,
        "rmtree",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("boom")),
    )

    result = await runner.run(source="main = Procedure { function() end }")

    assert result.status.value == "success"


@pytest.mark.asyncio
async def test_run_logs_cleanup_failure(monkeypatch, tmp_path: Path, caplog):
    runner = ContainerRunner(SandboxConfig())

    temp_dir = tmp_path / "workspace"
    temp_dir.mkdir()
    cleanup_called = {"value": False}

    async def fake_run_container(*_args, **_kwargs):
        return ExecutionResult.success(result={"ok": True})

    def boom(*_args, **_kwargs):
        cleanup_called["value"] = True
        raise RuntimeError("boom")

    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda **_kwargs: None)
    monkeypatch.setattr(container_runner_module.tempfile, "mkdtemp", lambda prefix: str(temp_dir))
    monkeypatch.setattr(runner, "_build_docker_command", lambda **_kwargs: ["docker"])
    monkeypatch.setattr(runner, "_run_container", fake_run_container)
    monkeypatch.setattr(container_runner_module.shutil, "rmtree", boom)

    with caplog.at_level(logging.WARNING, logger="tactus.sandbox.container_runner"):
        result = await runner.run(source="main = Procedure { function() end }")

    assert result.status.value == "success"
    assert cleanup_called["value"] is True
    assert any("Failed to cleanup temp dir" in record.message for record in caplog.records)


@pytest.mark.asyncio
async def test_run_forwards_lua_sandbox_limits_to_the_container(monkeypatch) -> None:
    runner = ContainerRunner(
        SandboxConfig(broker_transport="stdio", network="bridge", network_mode="bridge")
    )
    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda **_kwargs: None)
    monkeypatch.setattr(runner, "_build_docker_command", lambda *_args, **_kwargs: ["docker"])
    captured_requests = []

    async def fake_run_container(_docker_command, request, *_args, **_kwargs):
        captured_requests.append(request)
        return ExecutionResult.success(result={"ok": True})

    monkeypatch.setattr(runner, "_run_container", fake_run_container)

    await runner.run(
        source="Procedure { function() end }",
        lua_sandbox_limits={"memory_limit_mb": 64, "time_budget_seconds": 5},
    )

    assert captured_requests[0].lua_sandbox_limits == {
        "memory_limit_mb": 64,
        "time_budget_seconds": 5,
    }


def _network_commands(recorded_calls, verb):
    return [call for call in recorded_calls if call[:2] == ["network", verb]]


def test_default_network_mode_is_broker_only_with_no_container_network(tmp_path: Path) -> None:
    config = SandboxConfig()
    assert config.network_mode == "broker_only"
    runner = ContainerRunner(config)

    cmd = runner._build_docker_command(working_dir=tmp_path, execution_id="abc123")

    assert cmd[cmd.index("--network") + 1] == "none"
    assert "--add-host" not in cmd


def test_unknown_network_mode_is_rejected() -> None:
    with pytest.raises(ValueError):
        SandboxConfig(network_mode="open")


def test_bridge_mode_uses_the_given_per_run_network(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    runner = ContainerRunner(SandboxConfig(network_mode="bridge"))

    cmd = runner._build_docker_command(
        working_dir=tmp_path,
        execution_id="abc123",
        network_name="tactus-sandbox-abc123",
        host_gateway_address="172.30.0.1",
    )

    assert cmd[cmd.index("--network") + 1] == "tactus-sandbox-abc123"
    add_host_index = cmd.index("--add-host")
    assert cmd[add_host_index + 1] == "host.docker.internal:172.30.0.1"


def test_bridge_mode_with_named_network_keeps_that_network(tmp_path: Path) -> None:
    runner = ContainerRunner(SandboxConfig(network_mode="bridge", network="my-existing-net"))

    cmd = runner._build_docker_command(working_dir=tmp_path, execution_id="abc123")

    assert cmd[cmd.index("--network") + 1] == "my-existing-net"
    assert not runner.config.wants_per_run_network()


def test_network_none_wins_over_bridge_mode(tmp_path: Path) -> None:
    runner = ContainerRunner(SandboxConfig(network_mode="bridge", network="none"))

    cmd = runner._build_docker_command(working_dir=tmp_path, execution_id="abc123")

    assert cmd[cmd.index("--network") + 1] == "none"


@pytest.mark.asyncio
async def test_broker_only_run_creates_no_network_and_uses_stdio(
    monkeypatch, fake_docker_command_line
) -> None:
    runner = ContainerRunner(SandboxConfig(broker_transport="tcp"))
    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda **_kwargs: None)
    captured = {}

    def fake_build(*_args, **kwargs):
        captured.update(kwargs)
        return ["docker"]

    async def fake_run_container(*_args, **_kwargs):
        return ExecutionResult.success(result={"ok": True})

    monkeypatch.setattr(runner, "_build_docker_command", fake_build)
    monkeypatch.setattr(runner, "_run_container", fake_run_container)

    result = await runner.run(source="Procedure { function() end }")

    assert result.status.value == "success"
    assert captured["extra_env"] == {"TACTUS_BROKER_SOCKET": STDIO_TRANSPORT_VALUE}
    assert captured["network_name"] == "none"
    assert fake_docker_command_line == []


@pytest.mark.asyncio
async def test_broker_only_rejects_tls_transport(monkeypatch) -> None:
    runner = ContainerRunner(SandboxConfig(broker_transport="tls"))
    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda **_kwargs: None)

    result = await runner.run(source="Procedure { function() end }")

    assert result.status.value == "error"
    assert "network_mode" in result.error


@pytest.mark.asyncio
async def test_bridge_run_creates_isolated_network_then_removes_it(
    monkeypatch, fake_docker_command_line
) -> None:
    runner = ContainerRunner(SandboxConfig(broker_transport="stdio", network_mode="bridge"))
    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda **_kwargs: None)
    captured = {}

    def fake_build(*_args, **kwargs):
        captured.update(kwargs)
        return ["docker"]

    async def fake_run_container(*_args, **_kwargs):
        assert len(_network_commands(fake_docker_command_line, "create")) == 1
        assert _network_commands(fake_docker_command_line, "rm") == []
        return ExecutionResult.success(result={"ok": True})

    monkeypatch.setattr(runner, "_build_docker_command", fake_build)
    monkeypatch.setattr(runner, "_run_container", fake_run_container)

    result = await runner.run(source="Procedure { function() end }")

    assert result.status.value == "success"
    create_call = _network_commands(fake_docker_command_line, "create")[0]
    network_name = create_call[-1]
    assert network_name.startswith("tactus-sandbox-")
    assert "com.docker.network.bridge.enable_icc=false" in create_call
    assert "--internal" not in create_call
    assert captured["network_name"] == network_name
    assert ["network", "rm", network_name] in fake_docker_command_line


@pytest.mark.asyncio
async def test_bridge_run_removes_network_when_the_container_fails(
    monkeypatch, fake_docker_command_line
) -> None:
    runner = ContainerRunner(SandboxConfig(broker_transport="stdio", network_mode="bridge"))
    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda **_kwargs: None)
    monkeypatch.setattr(runner, "_build_docker_command", lambda *_a, **_k: ["docker"])

    async def exploding_run_container(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(runner, "_run_container", exploding_run_container)

    result = await runner.run(source="Procedure { function() end }")

    assert result.status.value == "error"
    assert len(_network_commands(fake_docker_command_line, "rm")) >= 1


@pytest.mark.asyncio
async def test_bridge_run_removes_network_when_cancelled(
    monkeypatch, fake_docker_command_line
) -> None:
    runner = ContainerRunner(SandboxConfig(broker_transport="stdio", network_mode="bridge"))
    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda **_kwargs: None)
    monkeypatch.setattr(runner, "_build_docker_command", lambda *_a, **_k: ["docker"])

    async def cancelled_run_container(*_args, **_kwargs):
        raise asyncio.CancelledError()

    monkeypatch.setattr(runner, "_run_container", cancelled_run_container)

    with pytest.raises(asyncio.CancelledError):
        await runner.run(source="Procedure { function() end }")

    assert len(_network_commands(fake_docker_command_line, "rm")) == 1


@pytest.mark.asyncio
async def test_network_creation_failure_is_reported_and_nothing_runs(monkeypatch) -> None:
    runner = ContainerRunner(SandboxConfig(broker_transport="stdio", network_mode="bridge"))
    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda **_kwargs: None)
    calls = []

    async def failing_docker_cli(arguments):
        calls.append(list(arguments))
        return (1, "") if arguments[:2] == ["network", "create"] else (0, "")

    monkeypatch.setattr(runner, "_docker_cli", failing_docker_cli)

    result = await runner.run(source="Procedure { function() end }")

    assert result.status.value == "error"
    assert "sandbox network" in result.error
    assert not [call for call in calls if call[:2] == ["network", "rm"]]


@pytest.mark.asyncio
async def test_stale_networks_are_removed_only_when_old_and_well_named(monkeypatch) -> None:
    import time

    runner = ContainerRunner(SandboxConfig(network_mode="bridge"))
    now = int(time.time())
    calls = []

    async def fake_docker_cli(arguments):
        calls.append(list(arguments))
        if arguments[:2] == ["network", "ls"]:
            return 0, (
                f"tactus-sandbox-0123abcd {now - 3600}\n"
                f"tactus-sandbox-4567abcd {now - 5}\n"
                f"other-network {now - 3600}\n"
                f"tactus-sandbox-notahex1 {now - 3600}\n"
            )
        return 0, ""

    monkeypatch.setattr(runner, "_docker_cli", fake_docker_cli)

    await runner._remove_stale_run_networks()

    removals = [call for call in calls if call[:2] == ["network", "rm"]]
    assert removals == [["network", "rm", "tactus-sandbox-0123abcd"]]


@pytest.mark.asyncio
async def test_network_removal_retries_while_the_container_is_still_stopping(monkeypatch) -> None:
    runner = ContainerRunner(SandboxConfig(network_mode="bridge"))
    monkeypatch.setattr(container_runner_module, "NETWORK_REMOVAL_RETRY_SECONDS", 0)
    outcomes = iter([(1, ""), (1, ""), (0, "")])
    attempts = []

    async def fake_docker_cli(arguments):
        attempts.append(list(arguments))
        return next(outcomes)

    monkeypatch.setattr(runner, "_docker_cli", fake_docker_cli)

    await runner._remove_run_network("tactus-sandbox-abc123")

    assert len(attempts) == 3


@pytest.mark.asyncio
async def test_host_declared_mode_warns_and_behaves_like_bridge(
    monkeypatch, caplog, fake_docker_command_line
) -> None:
    runner = ContainerRunner(SandboxConfig(broker_transport="stdio", network_mode="host_declared"))
    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda **_kwargs: None)
    monkeypatch.setattr(runner, "_build_docker_command", lambda *_a, **_k: ["docker"])

    async def fake_run_container(*_args, **_kwargs):
        return ExecutionResult.success(result={"ok": True})

    monkeypatch.setattr(runner, "_run_container", fake_run_container)

    with caplog.at_level(logging.WARNING):
        result = await runner.run(source="Procedure { function() end }")

    assert result.status.value == "success"
    assert "host_declared" in caplog.text
    assert len(_network_commands(fake_docker_command_line, "create")) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("operator_requires_permit", [True, False])
async def test_run_forwards_the_operator_command_permit_requirement_into_the_container(
    monkeypatch, tmp_path: Path, operator_requires_permit: bool
) -> None:
    monkeypatch.delenv("TACTUS_REQUIRE_COMMAND_PERMIT", raising=False)
    runner = ContainerRunner(SandboxConfig())
    monkeypatch.setattr(runner, "_ensure_sandbox_up_to_date", lambda **_kwargs: None)
    environment_given_to_container = {}

    def capture_environment_then_stop(**keyword_arguments):
        environment_given_to_container.update(keyword_arguments["extra_env"])
        raise RuntimeError("stop before starting docker")

    monkeypatch.setattr(runner, "_build_docker_command", capture_environment_then_stop)

    await runner.run(
        source="Procedure { function() end }",
        working_dir=tmp_path,
        require_command_permit=operator_requires_permit,
    )

    assert (
        environment_given_to_container.get("TACTUS_REQUIRE_COMMAND_PERMIT") == "1"
    ) is operator_requires_permit
