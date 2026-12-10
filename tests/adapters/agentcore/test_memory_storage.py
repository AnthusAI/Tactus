import os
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
    storage.save_procedure_metadata(
        "proc-1", ProcedureMetadata(procedure_id="proc-1", state={"v": 2})
    )
    newest_commit = max(
        (
            event
            for event in fake_client.stored_events
            if event["metadata"]["record_type"]["stringValue"] == "snapshot_commit"
        ),
        key=lambda event: event["eventTimestamp"],
    )
    fake_client.stored_events.remove(newest_commit)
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
