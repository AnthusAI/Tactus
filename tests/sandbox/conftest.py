import pytest

from tactus.sandbox.container_runner import ContainerRunner


@pytest.fixture(autouse=True)
def fake_docker_command_line(monkeypatch):
    """Keep sandbox tests from ever calling the real docker command line."""
    recorded_calls = []

    async def fake_docker_cli(self, arguments):
        recorded_calls.append(list(arguments))
        return 0, ""

    monkeypatch.setattr(ContainerRunner, "_docker_cli", fake_docker_cli)
    return recorded_calls
