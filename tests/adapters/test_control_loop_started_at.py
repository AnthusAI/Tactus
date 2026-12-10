import builtins
from datetime import datetime, timezone

from tactus.adapters.control_loop import ControlLoopHandler
from tests.adapters.test_control_loop import DummyExecutionContext


def test_a_text_start_time_is_read_without_python_dateutil(monkeypatch):
    real_import = builtins.__import__

    def refuse_dateutil(name, *args, **kwargs):
        if name.startswith("dateutil"):
            raise ModuleNotFoundError("No module named 'dateutil'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", refuse_dateutil)
    handler = ControlLoopHandler(channels=[], execution_context=DummyExecutionContext())
    request = handler._build_request(
        procedure_id="proc-1",
        request_type="approval",
        message="Approve?",
        runtime_context={"started_at": "2026-12-10T16:00:00Z"},
    )
    assert request.runtime_context.started_at == datetime(2026, 12, 10, 16, tzinfo=timezone.utc)
