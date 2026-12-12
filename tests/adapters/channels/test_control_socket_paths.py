import os
import socket

import pytest

from tactus.adapters.channels import control_socket_paths as paths


@pytest.fixture
def runtime_directory(monkeypatch):
    import shutil
    import tempfile
    from pathlib import Path

    short_base = Path(tempfile.mkdtemp(prefix="tcs", dir="/tmp"))
    base = short_base / "r"
    base.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(base))
    yield base
    shutil.rmtree(short_base, ignore_errors=True)


def test_socket_directory_is_created_private(runtime_directory):
    socket_path = paths.default_control_socket_path("cli-example")
    assert socket_path.startswith(str(runtime_directory / "tactus"))
    assert (os.stat(runtime_directory / "tactus").st_mode & 0o777) == 0o700


def test_falls_back_to_home_directory(tmp_path, monkeypatch):
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert paths.control_socket_directory() == tmp_path / ".tactus" / "run"


def test_invalid_procedure_id_is_rejected(runtime_directory):
    with pytest.raises(ValueError):
        paths.default_control_socket_path("../x")


def test_directory_with_group_or_other_access_is_refused(runtime_directory):
    shared = runtime_directory / "tactus"
    shared.mkdir()
    os.chmod(shared, 0o755)
    with pytest.raises(paths.InsecureControlSocketError):
        paths.default_control_socket_path("proc")
    with pytest.raises(paths.InsecureControlSocketError):
        paths.discover_control_sockets()


def test_directory_owned_by_someone_else_is_refused(runtime_directory, monkeypatch):
    other_uid = os.getuid() + 1
    paths.ensure_private_socket_directory()
    monkeypatch.setattr(paths.os, "getuid", lambda: other_uid)
    with pytest.raises(paths.InsecureControlSocketError):
        paths.discover_control_sockets()


def test_discovery_lists_only_owned_sockets(runtime_directory):
    socket_directory = paths.ensure_private_socket_directory()
    socket_path = socket_directory / "tactus-control-a.sock"
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(socket_path))
    (socket_directory / "tactus-control-b.sock").write_text("not a socket")
    try:
        assert paths.discover_control_sockets() == [str(socket_path)]
    finally:
        server.close()


def test_socket_owned_by_other_user_is_refused(runtime_directory, monkeypatch):
    other_uid = os.getuid() + 1
    socket_directory = paths.ensure_private_socket_directory()
    socket_path = socket_directory / "tactus-control-a.sock"
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(socket_path))
    try:
        monkeypatch.setattr(paths.os, "getuid", lambda: other_uid)
        with pytest.raises(paths.InsecureControlSocketError):
            paths.verify_socket_owned_by_current_user(str(socket_path))
    finally:
        server.close()


def test_discovery_without_directory_returns_nothing(runtime_directory):
    assert paths.discover_control_sockets() == []


def test_legacy_sockets_are_reported_not_used(runtime_directory):
    assert paths.discover_control_sockets() == []
    assert isinstance(paths.legacy_control_sockets(), list)
