import json
import logging

import pytest

from tactus.adapters.file_storage import FileStorage
from tactus.core import state_integrity


def event(number):
    return {"record_type": "policy_event", "run_id": "r", "timestamp": number, "n": number}


def history_file(directory):
    return directory / "run.policy-events.jsonl"


def append_events(storage, count):
    for number in range(1, count + 1):
        storage.append_policy_event("run", event(number))


def test_history_round_trips_without_chain_fields(tmp_path):
    storage = FileStorage(str(tmp_path))
    append_events(storage, 3)
    assert storage.load_policy_events("run") == [event(1), event(2), event(3)]
    assert all("_chain_mac" in line for line in history_file(tmp_path).read_text().splitlines())


def test_a_deleted_middle_line_is_refused(tmp_path):
    append_events(FileStorage(str(tmp_path)), 4)
    lines = history_file(tmp_path).read_text().splitlines()
    del lines[1]
    history_file(tmp_path).write_text("\n".join(lines) + "\n")
    with pytest.raises(state_integrity.UnverifiedStateError) as refusal:
        FileStorage(str(tmp_path)).load_policy_events("run")
    assert "run.policy-events.jsonl" in str(refusal.value)
    assert "--accept-unverified-state" in str(refusal.value)


def test_deleted_trailing_lines_are_refused(tmp_path):
    append_events(FileStorage(str(tmp_path)), 4)
    lines = history_file(tmp_path).read_text().splitlines()
    history_file(tmp_path).write_text("\n".join(lines[:2]) + "\n")
    with pytest.raises(state_integrity.UnverifiedStateError):
        FileStorage(str(tmp_path)).load_policy_events("run")


def test_an_emptied_or_removed_history_file_is_refused(tmp_path):
    append_events(FileStorage(str(tmp_path)), 2)
    history_file(tmp_path).write_text("")
    with pytest.raises(state_integrity.UnverifiedStateError):
        FileStorage(str(tmp_path)).load_policy_events("run")
    history_file(tmp_path).unlink()
    with pytest.raises(state_integrity.UnverifiedStateError):
        FileStorage(str(tmp_path)).load_policy_events("run")


def test_an_edited_line_is_refused(tmp_path):
    append_events(FileStorage(str(tmp_path)), 3)
    lines = history_file(tmp_path).read_text().splitlines()
    edited = json.loads(lines[1])
    edited["n"] = 99
    lines[1] = json.dumps(edited)
    history_file(tmp_path).write_text("\n".join(lines) + "\n")
    with pytest.raises(state_integrity.UnverifiedStateError):
        FileStorage(str(tmp_path)).load_policy_events("run")


def test_reordered_lines_are_refused(tmp_path):
    append_events(FileStorage(str(tmp_path)), 3)
    lines = history_file(tmp_path).read_text().splitlines()
    history_file(tmp_path).write_text("\n".join([lines[1], lines[0], lines[2]]) + "\n")
    with pytest.raises(state_integrity.UnverifiedStateError):
        FileStorage(str(tmp_path)).load_policy_events("run")


def test_accepting_unverified_state_loads_a_damaged_history(tmp_path, caplog):
    append_events(FileStorage(str(tmp_path)), 3)
    lines = history_file(tmp_path).read_text().splitlines()
    history_file(tmp_path).write_text("\n".join(lines[1:]) + "\n")
    caplog.set_level(logging.WARNING)
    loaded = FileStorage(str(tmp_path), accept_unverified_state=True).load_policy_events("run")
    assert [record["n"] for record in loaded] == [2, 3]
    assert "does not match its signature" in caplog.text


def test_an_interrupted_write_before_the_head_update_still_loads(tmp_path):
    storage = FileStorage(str(tmp_path))
    append_events(storage, 2)
    head_before_last_append = (tmp_path / "run.policy-events.head").read_text()
    storage.append_policy_event("run", event(3))
    (tmp_path / "run.policy-events.head").write_text(head_before_last_append)
    assert len(FileStorage(str(tmp_path)).load_policy_events("run")) == 3


def test_compaction_keeps_the_history_verifiable(tmp_path):
    storage = FileStorage(str(tmp_path))
    append_events(storage, 5)
    removed = storage.compact_policy_events("run", lambda record: record["n"] >= 3)
    assert removed == 2
    assert [record["n"] for record in FileStorage(str(tmp_path)).load_policy_events("run")] == [
        3,
        4,
        5,
    ]
    storage.append_policy_event("run", event(6))
    assert len(FileStorage(str(tmp_path)).load_policy_events("run")) == 4


def test_unsigned_history_from_an_older_version_loads_with_a_warning_and_grows_signed(
    tmp_path, caplog
):
    history_file(tmp_path).write_text(json.dumps(event(1)) + "\n" + json.dumps(event(2)) + "\n")
    caplog.set_level(logging.WARNING)
    storage = FileStorage(str(tmp_path))
    assert len(storage.load_policy_events("run")) == 2
    assert "unsigned entries" in caplog.text

    storage.append_policy_event("run", event(3))
    reloaded = FileStorage(str(tmp_path)).load_policy_events("run")
    assert [record["n"] for record in reloaded] == [1, 2, 3]

    lines = history_file(tmp_path).read_text().splitlines()
    history_file(tmp_path).write_text("\n".join(lines[:2]) + "\n")
    with pytest.raises(state_integrity.UnverifiedStateError):
        FileStorage(str(tmp_path)).load_policy_events("run")


def test_a_run_that_resumes_refuses_a_history_with_deleted_lines(tmp_path):
    from tactus.policy.durable_policy_history import PolicyHistoryJournal

    storage = FileStorage(str(tmp_path))
    journal = PolicyHistoryJournal(storage, "run", "r")
    journal.append_fingerprints({"author": "sha256:a"})
    journal.append_fingerprints({"operator": "sha256:b"})
    lines = history_file(tmp_path).read_text().splitlines()
    history_file(tmp_path).write_text(lines[1] + "\n")
    with pytest.raises(state_integrity.UnverifiedStateError):
        PolicyHistoryJournal(
            FileStorage(str(tmp_path)), "run", "r"
        ).recorded_fingerprints_by_layer()
