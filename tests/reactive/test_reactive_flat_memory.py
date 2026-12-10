import gc
import tracemalloc

from tactus.core.runtime import TactusRuntime
from tactus.reactive.running_procedure import RunningReactiveProcedure
from tests.reactive.reactive_test_support import TOOL_AND_CHECKPOINT_SOURCE, email_event

WARM_UP_EVENT_COUNT = 500
MEASURED_EVENT_COUNT = 10_000
ALLOWED_HEAP_GROWTH_BYTES = 1_500_000


def _feed_events(running: RunningReactiveProcedure, event_count: int, id_prefix: str) -> None:
    for index in range(event_count):
        running.send(email_event(f"{id_prefix}-{index}", f"Refund please {index}"))
    assert running.wait_until_idle(timeout_seconds=300)


def _heap_growth_over_events(running: RunningReactiveProcedure) -> int:
    _feed_events(running, WARM_UP_EVENT_COUNT, "warm")
    gc.collect()
    tracemalloc.start()
    try:
        heap_before_bytes = tracemalloc.get_traced_memory()[0]
        _feed_events(running, MEASURED_EVENT_COUNT, "measured")
        gc.collect()
        heap_after_bytes = tracemalloc.get_traced_memory()[0]
    finally:
        tracemalloc.stop()
    return heap_after_bytes - heap_before_bytes


def test_ten_thousand_events_leave_the_heap_flat():
    running = RunningReactiveProcedure(
        source=TOOL_AND_CHECKPOINT_SOURCE, procedure_id="flat_memory"
    ).start()
    heap_growth_bytes = _heap_growth_over_events(running)
    final_result = running.stop()
    assert final_result["result"]["handled_event_count"] == WARM_UP_EVENT_COUNT + (
        MEASURED_EVENT_COUNT
    )
    assert heap_growth_bytes < ALLOWED_HEAP_GROWTH_BYTES


def test_the_heap_measurement_detects_growth_when_per_handler_clearing_is_disabled(monkeypatch):
    monkeypatch.setattr(TactusRuntime, "_clear_per_handler_accumulators", lambda self: None)
    running = RunningReactiveProcedure(
        source=TOOL_AND_CHECKPOINT_SOURCE, procedure_id="growing_memory"
    ).start()
    heap_growth_bytes = _heap_growth_over_events(running)
    running.stop()
    assert heap_growth_bytes > ALLOWED_HEAP_GROWTH_BYTES


def test_per_handler_accumulators_are_populated_during_and_empty_after_each_handler(
    monkeypatch,
):
    observed_counts = {}
    original_clear = TactusRuntime._clear_per_handler_accumulators

    def count_accumulators(runtime):
        return {
            "tool_calls": len(runtime.tool_primitive.get_all_calls()),
            "agent_history_messages": sum(
                len(history) for history in runtime.message_history_manager.histories.values()
            ),
            "checkpoints": len(runtime.execution_context.metadata.execution_log),
        }

    def observe_before_and_after_clearing(runtime):
        observed_counts["before"] = count_accumulators(runtime)
        original_clear(runtime)
        observed_counts["after"] = count_accumulators(runtime)

    monkeypatch.setattr(
        TactusRuntime, "_clear_per_handler_accumulators", observe_before_and_after_clearing
    )
    running = RunningReactiveProcedure(
        source=TOOL_AND_CHECKPOINT_SOURCE, procedure_id="accumulator_audit"
    ).start()
    _feed_events(running, 3, "audit")
    running.stop()
    assert observed_counts["before"]["tool_calls"] == 1
    assert observed_counts["after"] == {
        "tool_calls": 0,
        "agent_history_messages": 0,
        "checkpoints": 0,
    }
