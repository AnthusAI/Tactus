"""A host that stores procedures as data runs a session from source it loads itself."""

import pytest

from tactus.adapters.file_storage import FileStorage
from tactus.session import (
    DynamoDbSessionStorage,
    ProcedureSource,
    ShortRunHost,
    ShortRunHostConfigurationError,
)
from tests.session.support import FakeSessionTable

COUNTING_PROCEDURE_TEMPLATE = """
Procedure {
    input = { wait = field.boolean{default = false} },
    function(input)
        State.increment("runs")
        if input.wait then
            Procedure.defer({key = "cooling-off", resume_at = "2999-01-01T00:00:00Z", reason = "wait"})
        end
        return { runs = State.get("runs"), written_by = "%s" }
    end
}
"""

FIRST_VERSION = ProcedureSource(
    procedure_id="newsroom.counting",
    version_label="v1",
    source_text=COUNTING_PROCEDURE_TEMPLATE % "version one",
)
SECOND_VERSION = ProcedureSource(
    procedure_id="newsroom.counting",
    version_label="v2",
    source_text=COUNTING_PROCEDURE_TEMPLATE % "version two",
)


def host_without_a_packaged_procedure(tmp_path):
    return ShortRunHost(None, FileStorage(storage_dir=str(tmp_path)))


def test_a_session_runs_from_source_the_host_loaded_itself(tmp_path):
    outcome = host_without_a_packaged_procedure(tmp_path).handle(
        "desk", {}, procedure_source=FIRST_VERSION
    )
    assert outcome.completed, outcome
    assert outcome.result == {"runs": 1, "written_by": "version one"}


def test_one_session_keeps_its_state_across_two_versions_of_a_procedure(tmp_path):
    host = host_without_a_packaged_procedure(tmp_path)
    assert host.handle("desk", {}, procedure_source=FIRST_VERSION).completed
    second = host.handle("desk", {}, procedure_source=SECOND_VERSION)
    assert second.completed, second
    assert second.result == {"runs": 2, "written_by": "version two"}


def test_a_paused_run_refuses_to_resume_on_another_version_and_names_both(tmp_path):
    host = host_without_a_packaged_procedure(tmp_path)
    paused = host.handle("desk", {"wait": True}, procedure_source=FIRST_VERSION)
    assert paused.status == "WAITING_FOR_TIME"
    refused = host.handle("desk", {"wait": True}, procedure_source=SECOND_VERSION)
    assert not refused.completed and refused.status == "FAILED"
    assert "version v1" in refused.error and "version v2" in refused.error
    assert FIRST_VERSION.source_hash[:12] in refused.error
    assert SECOND_VERSION.source_hash[:12] in refused.error


def test_a_refused_resume_leaves_the_paused_run_as_it_was(tmp_path):
    host = host_without_a_packaged_procedure(tmp_path)
    host.handle("desk", {"wait": True}, procedure_source=FIRST_VERSION)
    storage = FileStorage(storage_dir=str(tmp_path))
    before = storage.load_procedure_metadata("desk")
    host.handle("desk", {"wait": True}, procedure_source=SECOND_VERSION)
    after = storage.load_procedure_metadata("desk")
    assert after.status == before.status == "WAITING_FOR_TIME"
    assert after.paused_procedure_source == FIRST_VERSION.to_record()
    assert len(after.execution_log) == len(before.execution_log)
    still_paused = host.handle("desk", {"wait": True}, procedure_source=FIRST_VERSION)
    assert still_paused.status == "WAITING_FOR_TIME"


def test_a_paused_run_resumes_on_another_version_when_the_host_accepts_the_change(tmp_path):
    host = host_without_a_packaged_procedure(tmp_path)
    host.handle("desk", {"wait": True}, procedure_source=FIRST_VERSION)
    accepted = host.handle(
        "desk",
        {"wait": True},
        procedure_source=SECOND_VERSION,
        accept_changed_procedure_version=True,
    )
    assert accepted.status == "WAITING_FOR_TIME", accepted
    recorded = FileStorage(storage_dir=str(tmp_path)).load_procedure_metadata("desk")
    assert recorded.paused_procedure_source == SECOND_VERSION.to_record()


def test_the_same_label_with_different_source_is_a_different_version(tmp_path):
    host = host_without_a_packaged_procedure(tmp_path)
    host.handle("desk", {"wait": True}, procedure_source=FIRST_VERSION)
    relabelled = ProcedureSource(
        procedure_id=FIRST_VERSION.procedure_id,
        version_label=FIRST_VERSION.version_label,
        source_text=SECOND_VERSION.source_text,
    )
    refused = host.handle("desk", {"wait": True}, procedure_source=relabelled)
    assert refused.status == "FAILED" and "source hash" in refused.error


def test_a_finished_run_places_no_limit_on_the_next_version(tmp_path):
    host = host_without_a_packaged_procedure(tmp_path)
    assert host.handle("desk", {}, procedure_source=FIRST_VERSION).completed
    recorded = FileStorage(storage_dir=str(tmp_path)).load_procedure_metadata("desk")
    assert recorded.paused_procedure_source == {}
    assert host.handle("desk", {}, procedure_source=SECOND_VERSION).completed


def test_a_host_without_a_procedure_path_needs_source_on_every_call(tmp_path):
    with pytest.raises(ShortRunHostConfigurationError):
        host_without_a_packaged_procedure(tmp_path).handle("desk", {})


def test_a_packaged_procedure_still_runs_and_records_no_version(tmp_path):
    procedure_path = tmp_path / "counting.tac"
    procedure_path.write_text(FIRST_VERSION.source_text)
    host = ShortRunHost(procedure_path, FileStorage(storage_dir=str(tmp_path)))
    paused = host.handle("desk", {"wait": True})
    assert paused.status == "WAITING_FOR_TIME"
    recorded = FileStorage(storage_dir=str(tmp_path)).load_procedure_metadata("desk")
    assert recorded.paused_procedure_source == {}
    assert host.handle("desk", {"wait": True}).status == "WAITING_FOR_TIME"


def test_the_version_a_paused_run_started_on_survives_the_table_storage():
    table = FakeSessionTable()
    paused = ShortRunHost(None, DynamoDbSessionStorage(table)).handle(
        "desk", {"wait": True}, procedure_source=FIRST_VERSION
    )
    assert paused.status == "WAITING_FOR_TIME"
    refused = ShortRunHost(None, DynamoDbSessionStorage(table)).handle(
        "desk", {"wait": True}, procedure_source=SECOND_VERSION
    )
    assert refused.status == "FAILED" and "version v1" in refused.error


def test_the_recorded_version_round_trips_through_the_shared_metadata_codec():
    from tactus.adapters.metadata_codec import decode_procedure_metadata, encode_procedure_metadata
    from tactus.protocols.models import ProcedureMetadata

    paused = ProcedureMetadata(
        procedure_id="desk",
        status="WAITING_FOR_TIME",
        paused_procedure_source=FIRST_VERSION.to_record(),
    )
    assert (
        decode_procedure_metadata(encode_procedure_metadata(paused)).paused_procedure_source
        == FIRST_VERSION.to_record()
    )
    saved_before_this_field_existed = encode_procedure_metadata(paused)
    del saved_before_this_field_existed["paused_procedure_source"]
    assert decode_procedure_metadata(saved_before_this_field_existed).paused_procedure_source == {}


def test_the_recorded_version_travels_in_an_agentcore_memory_delta():
    from tactus.adapters.agentcore.memory_storage import (
        apply_metadata_delta,
        compute_metadata_delta,
    )
    from tactus.adapters.metadata_codec import encode_procedure_metadata
    from tactus.protocols.models import ProcedureMetadata

    running = encode_procedure_metadata(ProcedureMetadata(procedure_id="desk"))
    paused = encode_procedure_metadata(
        ProcedureMetadata(
            procedure_id="desk",
            status="WAITING_FOR_TIME",
            paused_procedure_source=FIRST_VERSION.to_record(),
        )
    )
    assert apply_metadata_delta(running, compute_metadata_delta(running, paused)) == paused
    assert apply_metadata_delta(paused, compute_metadata_delta(paused, running)) == running
