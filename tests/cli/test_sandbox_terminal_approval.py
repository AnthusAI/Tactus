import asyncio

import pytest
from datetime import datetime, timezone

from rich.console import Console

from tactus.adapters.channels.cli import CLIControlChannel
from tactus.cli.app import terminal_control_handler_for_sandbox


def control_request_data():
    return {
        "request_id": "r-1",
        "procedure_id": "p",
        "procedure_name": "ap",
        "invocation_id": "i",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "request_type": "approval",
        "message": "Ship it?",
        "default_value": False,
    }


def test_a_sandboxed_approval_is_answered_at_the_terminal(monkeypatch):
    monkeypatch.setattr("tactus.adapters.channels.is_interactive_terminal", lambda: True)
    monkeypatch.setattr(CLIControlChannel, "_prompt_for_input", lambda self, request: True)
    handler = terminal_control_handler_for_sandbox(Console(file=open("/dev/null", "w")))
    assert asyncio.run(handler(control_request_data())) == {
        "value": True,
        "timed_out": False,
        "channel_id": "cli",
    }


def test_a_cancelled_prompt_returns_the_default(monkeypatch):
    monkeypatch.setattr("tactus.adapters.channels.is_interactive_terminal", lambda: True)
    monkeypatch.setattr(CLIControlChannel, "_prompt_for_input", lambda self, request: None)
    handler = terminal_control_handler_for_sandbox(Console(file=open("/dev/null", "w")))
    response = asyncio.run(handler(control_request_data()))
    assert response["value"] is False and response["timed_out"] is True


def test_a_sandboxed_approval_without_a_terminal_fails_loudly_instead_of_refusing(monkeypatch):
    monkeypatch.setattr("tactus.adapters.channels.is_interactive_terminal", lambda: False)
    handler = terminal_control_handler_for_sandbox(Console(file=open("/dev/null", "w")))
    with pytest.raises(RuntimeError, match="no terminal"):
        asyncio.run(handler(control_request_data()))
