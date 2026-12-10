import pytest

from tactus.adapters.memory import MemoryStorage
from tactus.reactive.running_procedure import RunningReactiveProcedure
from tests.reactive.reactive_test_support import (
    APPROVAL_SOURCE,
    TOOL_AND_CHECKPOINT_SOURCE,
    ApprovalPausesOnceHandler,
    email_event,
)


def _checkpoint_log_length(storage: MemoryStorage, procedure_id: str) -> int:
    return len(storage.load_procedure_metadata(procedure_id).execution_log)


def test_checkpoints_are_cleared_when_a_handler_finishes_cleanly():
    storage = MemoryStorage()
    running = RunningReactiveProcedure(
        source=TOOL_AND_CHECKPOINT_SOURCE,
        procedure_id="clean_handlers",
        storage_backend=storage,
    ).start()
    for index in range(5):
        running.send(email_event(str(index), "Refund please"))
    assert running.wait_until_idle()
    running.stop()
    assert _checkpoint_log_length(storage, "clean_handlers") == 0


def test_a_paused_handler_keeps_its_checkpoints_and_resumes_to_completion():
    storage = MemoryStorage()
    approval_handler = ApprovalPausesOnceHandler()
    running = RunningReactiveProcedure(
        source=APPROVAL_SOURCE,
        procedure_id="paused_handler",
        storage_backend=storage,
        hitl_handler=approval_handler,
    ).start()
    running.send(email_event("m-1041", "Refund please"))
    assert running.wait_until_idle()

    assert running.paused_status == "WAITING_FOR_HUMAN"
    assert running.session_state.in_flight_event["id"] == "m-1041"
    assert _checkpoint_log_length(storage, "paused_handler") >= 1

    running.resume()
    running.send(email_event("m-1042", "Refund again"))
    assert running.wait_until_idle()
    final_result = running.stop()

    assert final_result["state"]["approvals"] == ["m-1041:true", "m-1042:true"]
    assert running.session_state.in_flight_event is None
    assert running.session_state.handled_event_count == 2
    assert _checkpoint_log_length(storage, "paused_handler") == 0
    assert approval_handler.request_count == 3


def test_resume_is_refused_while_running_and_when_not_paused():
    running = RunningReactiveProcedure(
        source=TOOL_AND_CHECKPOINT_SOURCE, procedure_id="not_paused"
    ).start()
    with pytest.raises(RuntimeError, match="already running"):
        running.resume()
    running.stop()
    with pytest.raises(RuntimeError, match="not paused"):
        running.resume()
