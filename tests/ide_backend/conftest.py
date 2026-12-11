import pytest
from flask.testing import FlaskClient

AUTOMATIC_TEST_TOKEN = "test-launch-token"


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "unauthenticated: test clients do not automatically present the launch token"
    )


@pytest.fixture(autouse=True)
def present_launch_token_by_default(request, monkeypatch):
    monkeypatch.setenv("TACTUS_IDE_TOKEN", AUTOMATIC_TEST_TOKEN)
    monkeypatch.setenv("TACTUS_IDE_ALLOW_WORKSPACE_ANYWHERE", "1")
    if request.node.get_closest_marker("unauthenticated"):
        return
    original_open = FlaskClient.open

    def open_with_token(self, *args, **kwargs):
        headers = dict(kwargs.pop("headers", None) or {})
        headers.setdefault("Authorization", f"Bearer {AUTOMATIC_TEST_TOKEN}")
        return original_open(self, *args, headers=headers, **kwargs)

    monkeypatch.setattr(FlaskClient, "open", open_with_token)
