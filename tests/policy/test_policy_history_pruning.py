import logging


from tactus.adapters.file_storage import FileStorage
from tactus.adapters.memory import MemoryStorage
from tactus.policy.decision_point import PolicyEvent
from tactus.policy.durable_policy_history import PolicyHistoryJournal
from tactus.policy.layered_decision_point import LayeredPolicyDecisionPoint
from tactus.policy.policy_history_pruning import (
    PolicyHistoryPruner,
    prune_policy_history,
    pruning_plan_for,
)
from tactus.policy.temporal_window_analysis import TemporalWindowAnalysis
from tests.policy.policy_pruning_equivalence_support import (
    SimulatedWallClock,
    decision_point_over,
)

AUTHOR_POLICY = """
@id("baseline")
permit (principal, action, resource);

@id("no_read_after_secret_write")
forbid (principal, action == Tactus::Action::"file.read", resource)
when temporal { formerly within 1h Tactus::Action::"file.write"::response{ input.path: "secret" } };
"""

OPERATOR_POLICY = """
@id("operator_baseline")
permit (principal, action, resource);

@id("operator_search_cap")
forbid (principal, action == Tactus::Action::"web.search", resource)
when temporal {
    3 <= count for (t: Timepoint). where (
        formerly within 6h (Tactus::Action::"web.search"::response{ input.query: _ } && tp(t))
    )
};
"""


def file_event(kind: str, action: str, path: str = "notes") -> PolicyEvent:
    return PolicyEvent(kind, action, "", "File", input_arguments={"path": path})


def two_layer_decision_point(storage, clock):
    author_point = decision_point_over(AUTHOR_POLICY, clock, "author")
    operator_point = decision_point_over(OPERATOR_POLICY, clock, "operator")
    journal = PolicyHistoryJournal(storage, "procedure", "run", whole_seconds_clock=clock)
    return LayeredPolicyDecisionPoint(
        [("operator", operator_point), ("author", author_point)],
        policy_history_journal=journal,
    )


def fill_history(layered_point, clock, event_count, seconds_between_events):
    for event_number in range(event_count):
        clock.current_seconds += seconds_between_events
        layered_point.request(file_event("request", "file.write", f"p{event_number}"))
        layered_point.record_outcome(file_event("response", "file.write", f"p{event_number}"))


def test_the_plan_uses_the_longest_window_across_author_and_operator_layers():
    clock = SimulatedWallClock()
    plan = pruning_plan_for(two_layer_decision_point(MemoryStorage(), clock))
    assert plan.pruning_is_enabled
    assert plan.longest_window_seconds == 6 * 3600


def test_pruning_drops_old_events_from_both_layers_and_the_journal_but_keeps_fingerprints():
    clock = SimulatedWallClock()
    storage = MemoryStorage()
    layered_point = two_layer_decision_point(storage, clock)
    layered_point.policy_history_journal.append_fingerprints({"author": "sha256:a"})
    fill_history(layered_point, clock, 200, 3600)
    stored_before = len(storage.load_policy_events("procedure"))

    result = prune_policy_history(layered_point, clock.current_seconds)

    assert result.pruned_event_count > 0
    assert result.compacted_record_count > 0
    stored_after = storage.load_policy_events("procedure")
    assert len(stored_after) < stored_before
    assert any(record["record_type"] == "policy_fingerprints" for record in stored_after)
    cutoff = clock.current_seconds - 6 * 3600 - 60
    assert all(
        record["timestamp"] >= cutoff
        for record in stored_after
        if record["record_type"] == "policy_event"
    )
    for _, layer_point in layered_point.layer_decision_points:
        assert all(event.timestamp >= cutoff for event in layer_point.recorded_events)


def test_pruned_history_still_gives_the_verdicts_of_the_full_history():
    clock = SimulatedWallClock()
    layered_point = two_layer_decision_point(MemoryStorage(), clock)
    for _ in range(3):
        clock.current_seconds += 60
        layered_point.request(
            PolicyEvent("request", "web.search", "", "Web", input_arguments={"query": "q"})
        )
        layered_point.record_outcome(
            PolicyEvent("response", "web.search", "", "Web", input_arguments={"query": "q"})
        )
    fill_history(layered_point, clock, 50, 10)
    prune_policy_history(layered_point, clock.current_seconds)
    denied = layered_point.request(
        PolicyEvent("request", "web.search", "", "Web", input_arguments={"query": "q"})
    )
    assert not denied.allowed
    assert "operator_search_cap" in denied.deciding_rule_identifiers


def test_an_unbounded_layer_disables_pruning_and_keeps_every_event():
    clock = SimulatedWallClock()
    storage = MemoryStorage()
    layered_point = two_layer_decision_point(storage, clock)
    operator_point = layered_point.decision_point_for_layer("operator")
    operator_point._temporal_window_analysis = TemporalWindowAnalysis(60.0, ("open_ended",))
    fill_history(layered_point, clock, 100, 3600)
    stored_before = len(storage.load_policy_events("procedure"))

    plan = pruning_plan_for(layered_point)
    result = prune_policy_history(layered_point, clock.current_seconds)

    assert not plan.pruning_is_enabled
    assert "open_ended" in plan.warning_text()
    assert result.pruned_event_count == 0
    assert len(storage.load_policy_events("procedure")) == stored_before


def test_starting_the_pruner_with_an_unbounded_rule_warns_clearly_and_runs_no_thread(caplog):
    clock = SimulatedWallClock()
    layered_point = two_layer_decision_point(MemoryStorage(), clock)
    layered_point.decision_point_for_layer("author")._temporal_window_analysis = (
        TemporalWindowAnalysis(0.0, ("no_window_rule",))
    )
    pruner = PolicyHistoryPruner(layered_point, interval_seconds=0.01)
    with caplog.at_level(logging.WARNING):
        pruner.start()
    pruner.stop()
    warning_messages = [record.getMessage() for record in caplog.records]
    assert any(
        "cannot be pruned" in message and "no_window_rule" in message
        for message in warning_messages
    )
    assert pruner._thread is None


def test_a_bounded_policy_starts_the_pruner_without_a_warning(caplog):
    layered_point = two_layer_decision_point(MemoryStorage(), SimulatedWallClock())
    pruner = PolicyHistoryPruner(layered_point, interval_seconds=3600)
    with caplog.at_level(logging.WARNING):
        pruner.start()
    assert pruner._thread is not None and pruner._thread.is_alive()
    pruner.stop()
    assert not [record for record in caplog.records if "cannot be pruned" in record.getMessage()]


def test_the_pruner_prunes_on_demand_using_its_own_clock():
    clock = SimulatedWallClock()
    layered_point = two_layer_decision_point(MemoryStorage(), clock)
    fill_history(layered_point, clock, 100, 3600)
    pruner = PolicyHistoryPruner(layered_point, wall_clock=clock)
    first_result = pruner.prune_now()
    second_result = pruner.prune_now()
    assert first_result.pruned_event_count > 0
    assert second_result.pruned_event_count == 0
    assert pruner.total_pruned_event_count == first_result.pruned_event_count


def test_file_storage_is_compacted_atomically_and_still_loads(tmp_path):
    clock = SimulatedWallClock()
    storage = FileStorage(str(tmp_path))
    layered_point = two_layer_decision_point(storage, clock)
    fill_history(layered_point, clock, 150, 3600)
    policy_event_file = tmp_path / "procedure.policy-events.jsonl"
    size_before = policy_event_file.stat().st_size

    result = prune_policy_history(layered_point, clock.current_seconds)

    assert result.compacted_record_count > 0
    assert policy_event_file.stat().st_size < size_before
    assert not list(tmp_path.glob("*.compacting"))
    reloaded = PolicyHistoryJournal(
        storage, "procedure", "run", whole_seconds_clock=clock
    ).recorded_policy_events()
    assert reloaded
    assert all(event.timestamp >= clock.current_seconds - 6 * 3600 - 60 for event in reloaded)


def test_compaction_leaves_other_runs_untouched():
    clock = SimulatedWallClock()
    storage = MemoryStorage()
    other_run_journal = PolicyHistoryJournal(
        storage, "procedure", "other-run", whole_seconds_clock=clock
    )
    other_run_journal.append_policy_event(file_event("request", "file.read"), {})
    clock.current_seconds += 10 * 86400
    layered_point = two_layer_decision_point(storage, clock)
    fill_history(layered_point, clock, 5, 1)
    prune_policy_history(layered_point, clock.current_seconds)
    assert len(other_run_journal.recorded_policy_events()) == 1


def test_a_backend_that_cannot_compact_is_left_alone():
    class AppendOnlyStorage:
        def __init__(self):
            self.records = []

        def append_policy_event(self, procedure_id, record):
            self.records.append(record)

        def load_policy_events(self, procedure_id):
            return list(self.records)

    clock = SimulatedWallClock()
    storage = AppendOnlyStorage()
    layered_point = two_layer_decision_point(storage, clock)
    fill_history(layered_point, clock, 50, 3600)
    stored_before = len(storage.records)
    result = prune_policy_history(layered_point, clock.current_seconds)
    assert result.pruned_event_count > 0
    assert result.compacted_record_count == 0
    assert len(storage.records) == stored_before


def test_timestamps_never_run_backwards_after_pruning_everything():
    clock = SimulatedWallClock()
    point = decision_point_over(AUTHOR_POLICY, clock)
    point.request(file_event("request", "file.read"))
    last_before = point.last_timestamp
    point.prune_history_older_than(last_before + 1000)
    assert point.recorded_events == []
    assert point.last_timestamp >= last_before
