import os

import pytest
from datetime import datetime, timezone

from tactus.adapters.agentcore.memory_storage import (
    AGENTCORE_JSON_PAYLOAD_LIMIT_BYTES,
    AgentCoreMemoryStorage,
    session_identifier_for_procedure,
)
from tactus.protocols.models import CheckpointEntry, HITLResponse, ProcedureMetadata
from tests.adapters.agentcore.fake_memory_client import FakeAgentCoreMemoryClient

import json


def build_storage(page_size_limit: int = 10):
    fake_client = FakeAgentCoreMemoryClient(page_size_limit=page_size_limit)
    return AgentCoreMemoryStorage("memory-1", client=fake_client), fake_client


def checkpoint_entry(position: int, result) -> CheckpointEntry:
    return CheckpointEntry(
        position=position,
        type="agent_turn",
        result=result,
        timestamp=datetime(2026, 12, 9, tzinfo=timezone.utc),
        run_id="run-1",
    )


def test_missing_procedure_loads_as_new_metadata():
    storage, _ = build_storage()
    metadata = storage.load_procedure_metadata("never-saved")
    assert metadata.procedure_id == "never-saved"
    assert metadata.execution_log == []


def test_metadata_round_trips_including_models_and_state():
    storage, _ = build_storage()
    original = ProcedureMetadata(
        procedure_id="proc-1",
        execution_log=[
            checkpoint_entry(0, {"answer": 42}),
            checkpoint_entry(
                1,
                HITLResponse(value=True, responded_at=datetime(2026, 12, 9, tzinfo=timezone.utc)),
            ),
        ],
        replay_index=2,
        state={"count": 3},
        status="WAITING_FOR_HUMAN",
        waiting_on_message_id="message-9",
    )
    storage.save_procedure_metadata("proc-1", original)
    restored = storage.load_procedure_metadata("proc-1")
    assert restored.execution_log[0].result == {"answer": 42}
    assert isinstance(restored.execution_log[1].result, HITLResponse)
    assert restored.execution_log[1].result.value is True
    assert restored.state == {"count": 3}
    assert restored.status == "WAITING_FOR_HUMAN"
    assert restored.waiting_on_message_id == "message-9"


def test_newest_snapshot_wins():
    storage, _ = build_storage()
    storage.save_procedure_metadata(
        "proc-1", ProcedureMetadata(procedure_id="proc-1", state={"v": 1})
    )
    storage.save_procedure_metadata(
        "proc-1", ProcedureMetadata(procedure_id="proc-1", state={"v": 2})
    )
    assert storage.get_state("proc-1") == {"v": 2}


def test_snapshot_larger_than_one_event_is_chunked_and_restored():
    storage, fake_client = build_storage()
    large_result = {"text": os.urandom(150_000).hex()}
    storage.save_procedure_metadata(
        "proc-1",
        ProcedureMetadata(procedure_id="proc-1", execution_log=[checkpoint_entry(0, large_result)]),
    )
    assert len(fake_client.stored_events) > 3
    for event in fake_client.stored_events:
        size = len(json.dumps(event["payload"][0]["json"]).encode("utf-8"))
        assert size < AGENTCORE_JSON_PAYLOAD_LIMIT_BYTES
    restored = storage.load_procedure_metadata("proc-1")
    assert restored.execution_log[0].result == large_result


def test_uncommitted_snapshot_chunks_are_ignored():
    storage, fake_client = build_storage()
    storage.save_procedure_metadata(
        "proc-1", ProcedureMetadata(procedure_id="proc-1", state={"v": 1})
    )
    fake_client.fail_on_create_number = fake_client.create_call_count + 2
    interrupted_storage = AgentCoreMemoryStorage("memory-1", client=fake_client)
    large_result = {"text": os.urandom(100_000).hex()}
    with pytest.raises(ConnectionError):
        interrupted_storage.save_procedure_metadata(
            "proc-1",
            ProcedureMetadata(
                procedure_id="proc-1",
                state={"v": 2},
                execution_log=[checkpoint_entry(0, large_result)],
            ),
        )
    assert len(fake_client.events_of_record_type("snapshot_chunk")) >= 2
    assert len(fake_client.events_of_record_type("snapshot_commit")) == 1
    assert storage.get_state("proc-1") == {"v": 1}


def test_policy_events_come_back_in_order_across_pages_and_new_instances():
    storage, fake_client = build_storage(page_size_limit=4)
    for index in range(11):
        storage.append_policy_event("proc-1", {"index": index})
    resumed_storage = AgentCoreMemoryStorage("memory-1", client=fake_client)
    resumed_storage.append_policy_event("proc-1", {"index": 11})
    assert [record["index"] for record in resumed_storage.load_policy_events("proc-1")] == list(
        range(12)
    )


def test_procedures_are_isolated_by_session():
    storage, _ = build_storage()
    storage.append_policy_event("proc-a", {"owner": "a"})
    storage.append_policy_event("proc-b", {"owner": "b"})
    assert storage.load_policy_events("proc-a") == [{"owner": "a"}]


def test_procedure_identifiers_become_valid_session_identifiers():
    odd_identifier = "procedure with spaces/and:colons " * 5
    session_identifier = session_identifier_for_procedure(odd_identifier)
    assert len(session_identifier) <= 100
    assert all(character.isalnum() or character in "-_" for character in session_identifier)
    assert session_identifier_for_procedure(odd_identifier) == session_identifier
    assert session_identifier_for_procedure("simple-id_1") == "simple-id_1"


def test_storage_satisfies_policy_history_requirements():
    from tactus.policy.durable_policy_history import storage_backend_keeps_policy_history

    storage, _ = build_storage()
    assert storage_backend_keeps_policy_history(storage)


def test_snapshots_are_compressed_and_unchanged_snapshots_are_not_rewritten():
    storage, fake_client = build_storage()
    repetitive_result = {"text": "abcdefgh" * 100_000}
    metadata = ProcedureMetadata(
        procedure_id="proc-1", execution_log=[checkpoint_entry(0, repetitive_result)]
    )
    storage.save_procedure_metadata("proc-1", metadata)
    assert len(fake_client.stored_events) == 2
    event_count_after_first_save = len(fake_client.stored_events)
    storage.save_procedure_metadata("proc-1", metadata)
    assert len(fake_client.stored_events) == event_count_after_first_save
    assert storage.load_procedure_metadata("proc-1").execution_log[0].result == repetitive_result


def test_snapshots_written_without_compression_still_load():
    import json as json_module

    storage, fake_client = build_storage()
    from tactus.adapters.agentcore.metadata_codec import encode_procedure_metadata

    document_text = json_module.dumps(
        encode_procedure_metadata(ProcedureMetadata(procedure_id="proc-1", state={"v": 7}))
    )
    for record_type, content in (
        ("snapshot_chunk", {"chunk_index": 0, "text": document_text}),
        ("snapshot_commit", {"snapshot_id": "legacy", "chunk_count": 1}),
    ):
        fake_client.create_event(
            memoryId="memory-1",
            actorId="tactus",
            sessionId="proc-1",
            eventTimestamp=1.0 if record_type == "snapshot_chunk" else 2.0,
            payload=[{"json": {"content": content}}],
            metadata={
                "record_type": {"stringValue": record_type},
                "snapshot_id": {"stringValue": "legacy"},
            },
        )
    assert storage.get_state("proc-1") == {"v": 7}


def test_saved_conversation_history_round_trips_through_memory():
    storage, _ = build_storage()
    saved_messages = [
        {"role": "user", "content": "Any news?"},
        {"role": "assistant", "content": "Your refund is on its way."},
    ]
    storage.save_procedure_metadata(
        "proc-1", ProcedureMetadata(procedure_id="proc-1", agent_histories={"desk": saved_messages})
    )
    assert storage.load_procedure_metadata("proc-1").agent_histories == {"desk": saved_messages}


def record_stored_size(fake_client, record_type):
    return [
        len(json.dumps(event["payload"][0]["json"]).encode("utf-8"))
        for event in fake_client.events_of_record_type(record_type)
    ]


def save_steps(storage, procedure_id, step_count, characters_per_step=2_000, start=0):
    metadata = storage.load_procedure_metadata(procedure_id)
    for step in range(start, start + step_count):
        metadata.execution_log.append(
            checkpoint_entry(step, {"text": os.urandom(characters_per_step // 2).hex()})
        )
        metadata.replay_index = step + 1
        storage.save_procedure_metadata(procedure_id, metadata)
    return metadata


def bytes_written_for_steps(step_count):
    storage, fake_client = build_storage()
    save_steps(storage, "proc-1", step_count)
    assert len(storage.load_procedure_metadata("proc-1").execution_log) == step_count
    return fake_client.total_payload_bytes_written


def test_bytes_written_grow_close_to_linearly_with_the_number_of_saved_steps():
    bytes_for_100 = bytes_written_for_steps(100)
    bytes_for_200 = bytes_written_for_steps(200)
    bytes_for_400 = bytes_written_for_steps(400)
    assert bytes_for_200 / bytes_for_100 < 2.6
    assert bytes_for_400 / bytes_for_200 < 2.6
    raw_bytes_of_400_steps = 400 * 2_000
    assert bytes_for_400 < 4 * raw_bytes_of_400_steps


def test_a_saved_step_after_a_large_snapshot_writes_one_small_delta_event():
    storage, fake_client = build_storage()
    save_steps(storage, "proc-1", 50)
    snapshot_commit_count = len(fake_client.events_of_record_type("snapshot_commit"))
    events_before = len(fake_client.stored_events)
    bytes_before = fake_client.total_payload_bytes_written
    save_steps(storage, "proc-1", 1, start=50)
    assert len(fake_client.stored_events) == events_before + 1
    assert len(fake_client.events_of_record_type("snapshot_commit")) == snapshot_commit_count
    assert fake_client.total_payload_bytes_written - bytes_before < 4_000


def test_loading_applies_the_deltas_of_the_newest_snapshot_in_order():
    storage, fake_client = build_storage()
    original = save_steps(storage, "proc-1", 12)
    original.state["answer"] = 42
    original.lua_state = {"cursor": 3}
    original.status = "WAITING_FOR_HUMAN"
    original.waiting_on_message_id = "message-1"
    storage.save_procedure_metadata("proc-1", original)
    assert fake_client.events_of_record_type("snapshot_delta")
    restored = AgentCoreMemoryStorage("memory-1", client=fake_client).load_procedure_metadata(
        "proc-1"
    )
    assert restored.model_dump() == original.model_dump()


def test_deltas_carry_removed_state_keys_changed_steps_and_shortened_logs():
    storage, fake_client = build_storage()
    metadata = save_steps(storage, "proc-1", 6, characters_per_step=40)
    metadata.state = {"keep": 1, "drop": 2}
    storage.save_procedure_metadata("proc-1", metadata)
    del metadata.state["drop"]
    metadata.execution_log[2] = checkpoint_entry(2, {"text": "rewritten"})
    storage.save_procedure_metadata("proc-1", metadata)
    metadata.execution_log = metadata.execution_log[:3]
    metadata.replay_index = 3
    storage.save_procedure_metadata("proc-1", metadata)
    restored = AgentCoreMemoryStorage("memory-1", client=fake_client).load_procedure_metadata(
        "proc-1"
    )
    assert restored.state == {"keep": 1}
    assert len(restored.execution_log) == 3
    assert restored.execution_log[2].result == {"text": "rewritten"}
    assert restored.replay_index == 3


def test_unchanged_metadata_writes_nothing():
    storage, fake_client = build_storage()
    metadata = save_steps(storage, "proc-1", 3)
    events_before = len(fake_client.stored_events)
    storage.save_procedure_metadata("proc-1", metadata)
    assert len(fake_client.stored_events) == events_before


def test_a_new_full_snapshot_is_written_when_the_deltas_outgrow_the_snapshot():
    storage, fake_client = build_storage()
    save_steps(storage, "proc-1", 60)
    assert len(fake_client.events_of_record_type("snapshot_commit")) > 1
    newest_commit = max(
        fake_client.events_of_record_type("snapshot_commit"),
        key=lambda event: event["eventTimestamp"],
    )
    snapshot_id = newest_commit["payload"][0]["json"]["content"]["snapshot_id"]
    deltas_of_newest = [
        event
        for event in fake_client.events_of_record_type("snapshot_delta")
        if event["metadata"]["snapshot_id"]["stringValue"] == snapshot_id
    ]
    assert len(deltas_of_newest) < 60


def test_a_new_full_snapshot_is_written_after_too_many_delta_events(monkeypatch):
    monkeypatch.setattr(
        "tactus.adapters.agentcore.memory_storage.MAXIMUM_DELTA_EVENTS_PER_SNAPSHOT", 5
    )
    storage, fake_client = build_storage()
    metadata = ProcedureMetadata(procedure_id="proc-1")
    storage.save_procedure_metadata("proc-1", metadata)
    for value in range(12):
        metadata.state["counter"] = value
        storage.save_procedure_metadata("proc-1", metadata)
    assert len(fake_client.events_of_record_type("snapshot_commit")) == 3
    assert storage.get_state("proc-1") == {"counter": 11}


def test_a_step_too_large_for_a_delta_event_becomes_a_chunked_snapshot():
    storage, fake_client = build_storage()
    metadata = save_steps(storage, "proc-1", 2, characters_per_step=100)
    commits_before = len(fake_client.events_of_record_type("snapshot_commit"))
    large_result = {"text": os.urandom(150_000).hex()}
    metadata.execution_log.append(checkpoint_entry(2, large_result))
    storage.save_procedure_metadata("proc-1", metadata)
    assert len(fake_client.events_of_record_type("snapshot_commit")) == commits_before + 1
    for event in fake_client.stored_events:
        assert (
            len(json.dumps(event["payload"][0]["json"]).encode("utf-8"))
            < AGENTCORE_JSON_PAYLOAD_LIMIT_BYTES
        )
    assert storage.load_procedure_metadata("proc-1").execution_log[2].result == large_result


def test_a_write_lost_between_events_leaves_the_last_saved_state_readable_and_retryable():
    storage, fake_client = build_storage()
    metadata = save_steps(storage, "proc-1", 3, characters_per_step=40)
    fake_client.fail_on_create_number = fake_client.create_call_count + 1
    metadata.execution_log.append(checkpoint_entry(3, {"text": "lost"}))
    with pytest.raises(ConnectionError):
        storage.save_procedure_metadata("proc-1", metadata)
    reader = AgentCoreMemoryStorage("memory-1", client=fake_client)
    assert len(reader.load_procedure_metadata("proc-1").execution_log) == 3
    storage.save_procedure_metadata("proc-1", metadata)
    assert len(reader.load_procedure_metadata("proc-1").execution_log) == 4


def test_a_crash_before_the_commit_of_a_new_snapshot_keeps_the_old_snapshot_and_its_deltas(
    monkeypatch,
):
    monkeypatch.setattr(
        "tactus.adapters.agentcore.memory_storage.MAXIMUM_DELTA_EVENTS_PER_SNAPSHOT", 3
    )
    storage, fake_client = build_storage()
    metadata = ProcedureMetadata(procedure_id="proc-1")
    storage.save_procedure_metadata("proc-1", metadata)
    for value in range(3):
        metadata.state["counter"] = value
        storage.save_procedure_metadata("proc-1", metadata)
    commit_create_number = fake_client.create_call_count + 2
    fake_client.fail_on_create_number = commit_create_number
    metadata.state["counter"] = 99
    with pytest.raises(ConnectionError):
        storage.save_procedure_metadata("proc-1", metadata)
    assert len(fake_client.events_of_record_type("snapshot_commit")) == 1
    assert len(fake_client.events_of_record_type("snapshot_chunk")) == 2
    reader = AgentCoreMemoryStorage("memory-1", client=fake_client)
    assert reader.get_state("proc-1") == {"counter": 2}


def test_a_missing_delta_ends_the_replay_at_the_last_contiguous_delta():
    storage, fake_client = build_storage()
    metadata = ProcedureMetadata(procedure_id="proc-1")
    storage.save_procedure_metadata("proc-1", metadata)
    for value in range(4):
        metadata.state["counter"] = value
        storage.save_procedure_metadata("proc-1", metadata)
    third_delta = next(
        event
        for event in fake_client.events_of_record_type("snapshot_delta")
        if event["payload"][0]["json"]["content"]["delta_sequence"] == 2
    )
    fake_client.stored_events.remove(third_delta)
    assert storage.get_state("proc-1") == {"counter": 1}


def test_a_delta_written_twice_for_one_sequence_uses_the_newest():
    storage, fake_client = build_storage()
    metadata = ProcedureMetadata(procedure_id="proc-1")
    storage.save_procedure_metadata("proc-1", metadata)
    metadata.state["counter"] = 1
    storage.save_procedure_metadata("proc-1", metadata)
    first_delta = fake_client.events_of_record_type("snapshot_delta")[0]
    duplicate = json.loads(json.dumps(first_delta))
    duplicate["eventId"] = "duplicate"
    duplicate["eventTimestamp"] = first_delta["eventTimestamp"] + 1.0
    content = duplicate["payload"][0]["json"]["content"]
    content["text"] = json.dumps({"state": {"set": {"counter": 7}, "removed": []}})
    content["encoding"] = "json"
    fake_client.stored_events.append(duplicate)
    assert storage.get_state("proc-1") == {"counter": 7}


def write_legacy_snapshot(fake_client, procedure_id, document, compressed, timestamp):
    from tactus.adapters.agentcore.memory_storage import encode_snapshot_text

    text = encode_snapshot_text(json.dumps(document)) if compressed else json.dumps(document)
    commit = {"snapshot_id": "legacy", "chunk_count": 1}
    if compressed:
        commit["encoding"] = "zlib+base64"
    for record_type, content, moment in (
        ("snapshot_chunk", {"chunk_index": 0, "text": text}, timestamp),
        ("snapshot_commit", commit, timestamp + 1.0),
    ):
        fake_client.create_event(
            memoryId="memory-1",
            actorId="tactus",
            sessionId=procedure_id,
            eventTimestamp=moment,
            payload=[{"json": {"content": content}}],
            metadata={
                "record_type": {"stringValue": record_type},
                "snapshot_id": {"stringValue": "legacy"},
            },
        )


def test_a_compressed_snapshot_from_before_deltas_loads_and_is_extended_with_deltas():
    from tactus.adapters.agentcore.metadata_codec import encode_procedure_metadata

    storage, fake_client = build_storage()
    legacy_metadata = ProcedureMetadata(
        procedure_id="proc-1",
        execution_log=[checkpoint_entry(0, {"answer": 1})],
        replay_index=1,
        state={"v": 1},
        status="RUNNING",
    )
    write_legacy_snapshot(
        fake_client, "proc-1", encode_procedure_metadata(legacy_metadata), True, 10.0
    )
    loaded = storage.load_procedure_metadata("proc-1")
    assert loaded.execution_log[0].result == {"answer": 1}
    loaded.execution_log.append(checkpoint_entry(1, {"answer": 2}))
    loaded.status = "COMPLETED"
    storage.save_procedure_metadata("proc-1", loaded)
    assert len(fake_client.events_of_record_type("snapshot_commit")) == 1
    assert len(fake_client.events_of_record_type("snapshot_delta")) == 1
    restored = AgentCoreMemoryStorage("memory-1", client=fake_client).load_procedure_metadata(
        "proc-1"
    )
    assert [entry.result for entry in restored.execution_log] == [{"answer": 1}, {"answer": 2}]
    assert restored.status == "COMPLETED"


def test_a_snapshot_document_without_newer_fields_loads_with_defaults():
    storage, fake_client = build_storage()
    write_legacy_snapshot(
        fake_client,
        "proc-1",
        {"procedure_id": "proc-1", "execution_log": [], "state": {"v": 1}},
        False,
        10.0,
    )
    loaded = storage.load_procedure_metadata("proc-1")
    assert loaded.state == {"v": 1}
    assert loaded.status == "RUNNING"
    loaded.status = "COMPLETED"
    storage.save_procedure_metadata("proc-1", loaded)
    assert storage.read_procedure_status("proc-1").status == "COMPLETED"


def test_state_set_after_a_load_writes_one_delta_without_reading_events_again():
    storage, fake_client = build_storage()
    save_steps(storage, "proc-1", 3, characters_per_step=40)
    storage.load_procedure_metadata("proc-1")
    list_calls_before = fake_client.list_call_count
    events_before = len(fake_client.stored_events)
    storage.state_set("proc-1", "answer", {"nested": [1, 2]})
    assert fake_client.list_call_count == list_calls_before
    assert len(fake_client.stored_events) == events_before + 1
    assert storage.get_state("proc-1") == {"answer": {"nested": [1, 2]}}


def test_state_set_on_a_procedure_never_saved_starts_a_snapshot():
    storage, fake_client = build_storage()
    storage.state_set("proc-1", "answer", 1)
    assert len(fake_client.events_of_record_type("snapshot_commit")) == 1
    assert storage.get_state("proc-1") == {"answer": 1}


def test_status_of_a_procedure_that_was_never_saved_is_unknown():
    storage, _ = build_storage()
    assert storage.read_procedure_status("never-saved") is None


def test_status_updates_are_deltas_and_the_reader_returns_the_latest_status():
    storage, fake_client = build_storage()
    save_steps(storage, "proc-1", 4, characters_per_step=40)
    assert storage.read_procedure_status("proc-1").status == "RUNNING"
    storage.update_procedure_status("proc-1", "WAITING_FOR_HUMAN", "message-3")
    waiting_report = AgentCoreMemoryStorage("memory-1", client=fake_client).read_procedure_status(
        "proc-1"
    )
    assert waiting_report.status == "WAITING_FOR_HUMAN"
    assert waiting_report.waiting_on_message_id == "message-3"
    assert waiting_report.checkpoint_count == 4
    storage.update_procedure_status("proc-1", "COMPLETED")
    completed_report = AgentCoreMemoryStorage("memory-1", client=fake_client).read_procedure_status(
        "proc-1"
    )
    assert completed_report.status == "COMPLETED"
    assert completed_report.waiting_on_message_id is None


def test_metadata_delta_helpers_round_trip_every_field_kind():
    from tactus.adapters.agentcore.memory_storage import (
        apply_metadata_delta,
        compute_metadata_delta,
    )

    baseline = {
        "procedure_id": "p",
        "execution_log": [{"position": 0}, {"position": 1}],
        "replay_index": 2,
        "state": {"a": 1, "b": 2},
        "lua_state": {},
        "agent_histories": {"desk": [1]},
        "status": "RUNNING",
        "waiting_on_message_id": None,
    }
    changed = {
        "procedure_id": "p",
        "execution_log": [{"position": 0}, {"position": 1, "x": 1}, {"position": 2}],
        "replay_index": 3,
        "state": {"a": 1, "c": 3},
        "lua_state": {"k": "v"},
        "agent_histories": {},
        "status": "WAITING_FOR_TIME",
        "waiting_on_message_id": "m",
    }
    delta = compute_metadata_delta(baseline, changed)
    assert apply_metadata_delta(baseline, delta) == changed
    assert compute_metadata_delta(changed, changed) == {}
