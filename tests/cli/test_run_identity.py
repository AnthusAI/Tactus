from datetime import datetime, timezone
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tactus.adapters.file_storage import FileStorage
from tactus.adapters.memory import MemoryStorage
from tactus.cli import run_identity as identity
from tactus.cli.app import app

PROCEDURE_FILE = Path("/work/adder.tac")
PROCEDURE_ID = "cli-adder"


def begin(storage, inputs, source="source one", fresh=False, **overrides):
    return identity.begin_command_line_run(
        storage_backend=storage,
        procedure_file=overrides.get("procedure_file", PROCEDURE_FILE),
        procedure_id=PROCEDURE_ID,
        task_name=overrides.get("task_name"),
        inputs=inputs,
        source_text=source,
        fresh=fresh,
    )


@pytest.fixture
def storage(tmp_path):
    return FileStorage(storage_dir=str(tmp_path / "storage"))


def test_hash_of_inputs_differs_by_value_and_task_but_not_by_key_order():
    assert identity.hash_of_task_and_inputs(None, {"a": 1, "b": 2}) == (
        identity.hash_of_task_and_inputs(None, {"b": 2, "a": 1})
    )
    assert identity.hash_of_task_and_inputs(None, {"n": 1}) != (
        identity.hash_of_task_and_inputs(None, {"n": 5})
    )
    assert identity.hash_of_task_and_inputs("a", {}) != identity.hash_of_task_and_inputs("b", {})


def test_run_ids_are_unique_and_file_safe():
    first = identity.new_run_id(Path("my file!.tac"))
    second = identity.new_run_id(Path("my file!.tac"))
    assert first != second
    assert first.startswith("my-file")


def test_inputs_round_trip_through_command_line_arguments():
    arguments = identity.command_line_arguments_for_inputs(
        {"name": "x", "n": 5, "flag": True, "items": [1, 2]}
    )
    assert arguments == [
        "--param",
        "name=x",
        "--param",
        "n=5",
        "--param",
        "flag=true",
        "--param",
        "items=[1, 2]",
    ]


def test_first_run_starts_new_and_is_saved_as_running(storage):
    run = begin(storage, {"n": 1})
    assert run.decision.kind == identity.DECISION_START_NEW
    saved = storage.load_run(run.run_id)
    assert saved.status == "RUNNING"
    assert saved.inputs == {"n": 1}
    assert saved.procedure_id == PROCEDURE_ID


def test_finished_run_is_never_replayed_whatever_the_inputs(storage):
    first = begin(storage, {"n": 1})
    first.conclude({"success": True, "result": {"total": 1}}, False)
    same_inputs = begin(storage, {"n": 1})
    other_inputs = begin(storage, {"n": 5})
    assert same_inputs.run_id != first.run_id
    assert other_inputs.run_id != first.run_id
    assert same_inputs.decision.kind == identity.DECISION_START_NEW
    assert storage.load_run(first.run_id).result == {"total": 1}


def test_unfinished_run_resumes_with_same_inputs_and_source(storage):
    first = begin(storage, {"n": 1})
    first.conclude(None, False)
    assert storage.load_run(first.run_id).status == "PAUSED"
    second = begin(storage, {"n": 1})
    assert second.decision.kind == identity.DECISION_RESUME
    assert second.run_id == first.run_id
    assert "Resuming run" in second.decision.notice


@pytest.mark.parametrize(
    "changed", [{"inputs": {"n": 5}}, {"source": "edited source"}], ids=["inputs", "source"]
)
def test_paused_run_refuses_loudly_when_inputs_or_source_change(storage, changed):
    first = begin(storage, {"n": 1})
    first.conclude(None, False)
    second = begin(
        storage, changed.get("inputs", {"n": 1}), source=changed.get("source", "source one")
    )
    assert second.decision.kind == identity.DECISION_REFUSE
    assert first.run_id in second.decision.refusal
    assert "--fresh" in second.decision.refusal
    assert storage.load_run(first.run_id).status == "PAUSED"


def test_interrupted_run_that_is_still_marked_running_is_not_overwritten(storage):
    first = begin(storage, {"n": 1})
    second = begin(storage, {"n": 2})
    assert second.decision.kind == identity.DECISION_REFUSE
    assert first.run_id in second.decision.refusal


def test_failed_run_is_retried_with_same_inputs_and_replaced_when_they_change(storage):
    first = begin(storage, {"n": 1})
    first.conclude({"success": False, "error": "boom"}, False)
    assert storage.load_run(first.run_id).error == "boom"
    retry = begin(storage, {"n": 1})
    assert retry.run_id == first.run_id
    retry.conclude({"success": False, "error": "boom"}, False)
    replacement = begin(storage, {"n": 2})
    assert replacement.decision.kind == identity.DECISION_START_NEW
    assert "new run" in replacement.decision.notice
    assert storage.load_run(first.run_id).status == identity.STATUS_DISCARDED


def test_fresh_discards_an_unfinished_run(storage):
    first = begin(storage, {"n": 1})
    first.conclude(None, False)
    fresh = begin(storage, {"n": 1}, fresh=True)
    assert fresh.decision.kind == identity.DECISION_START_NEW
    assert fresh.run_id != first.run_id
    assert "--fresh" in fresh.decision.notice
    assert storage.load_run(first.run_id).status == identity.STATUS_DISCARDED


def test_starting_a_new_run_clears_saved_steps_and_state_of_the_procedure(storage):
    from tactus.protocols.models import CheckpointEntry

    metadata = storage.load_procedure_metadata(PROCEDURE_ID)
    metadata.execution_log.append(
        CheckpointEntry(
            position=0,
            type="explicit_checkpoint",
            result=1,
            timestamp=datetime.now(timezone.utc),
            run_id="old",
        )
    )
    metadata.state = {"leftover": True}
    storage.save_procedure_metadata(PROCEDURE_ID, metadata)
    begin(storage, {"n": 1})
    cleared = storage.load_procedure_metadata(PROCEDURE_ID)
    assert cleared.execution_log == []
    assert cleared.state == {}


def test_conclude_marks_the_state_file_with_how_the_run_ended(storage):
    completed = begin(storage, {"n": 1})
    completed.conclude({"success": True, "result": {"total": 1}}, False)
    assert storage.load_procedure_metadata(PROCEDURE_ID).status == "COMPLETED"
    failed = begin(storage, {"n": 1})
    failed.conclude(None, True)
    assert storage.load_procedure_metadata(PROCEDURE_ID).status == "FAILED"
    paused = begin(storage, {"n": 1})
    paused.conclude({"success": True, "status": "WAITING_FOR_TIME"}, False)
    assert storage.load_procedure_metadata(PROCEDURE_ID).status == "WAITING_FOR_TIME"


def test_memory_storage_gets_an_id_but_saves_nothing():
    run = begin(MemoryStorage(), {"n": 1})
    assert run.decision.kind == identity.DECISION_START_NEW
    assert run.run_id.startswith("adder-")
    status = run.conclude({"success": True, "result": 1}, False)
    assert status == "COMPLETED"
    assert "nothing was saved" in " ".join(run.closing_lines(status))


def test_resolve_run_id_accepts_a_unique_prefix(storage):
    run = begin(storage, {"n": 1})
    assert identity.resolve_run_id(storage, run.run_id[:12]).run_id == run.run_id
    with pytest.raises(FileNotFoundError):
        identity.resolve_run_id(storage, "nothing-like-it")
    run.conclude({"success": True, "result": 1}, False)
    begin(storage, {"n": 1})
    with pytest.raises(ValueError):
        identity.resolve_run_id(storage, "adder-")


def test_runs_and_resume_commands(tmp_path):
    storage_directory = tmp_path / "storage"
    storage = FileStorage(storage_dir=str(storage_directory))
    procedure_file = tmp_path / "adder.tac"
    procedure_file.write_text("source one")
    run = begin(storage, {"n": 3}, procedure_file=procedure_file)
    run.conclude({"success": True, "result": {"total": 6}}, False)
    runner = CliRunner()

    listed = runner.invoke(app, ["runs", "--storage-path", str(storage_directory)])
    assert listed.exit_code == 0
    assert run.run_id in listed.output.replace("\n", "").replace("│", "").replace(" ", "")

    resumed = runner.invoke(app, ["resume", run.run_id, "--storage-path", str(storage_directory)])
    assert resumed.exit_code == 0
    assert "already completed" in resumed.output

    missing = runner.invoke(app, ["resume", "nope", "--storage-path", str(storage_directory)])
    assert missing.exit_code == 1


def test_resume_refuses_when_the_source_changed(tmp_path):
    storage_directory = tmp_path / "storage"
    storage = FileStorage(storage_dir=str(storage_directory))
    procedure_file = tmp_path / "adder.tac"
    procedure_file.write_text("source one")
    run = begin(storage, {"n": 3}, procedure_file=procedure_file)
    run.conclude(None, False)
    procedure_file.write_text("edited")
    result = CliRunner().invoke(
        app, ["resume", run.run_id, "--storage-path", str(storage_directory)]
    )
    assert result.exit_code == 1
    assert "changed since" in result.output.replace("\n", " ")


def test_run_options_are_saved_with_the_run(storage):
    run = identity.begin_command_line_run(
        storage_backend=storage,
        procedure_file=PROCEDURE_FILE,
        procedure_id=PROCEDURE_ID,
        task_name=None,
        inputs={},
        source_text="source one",
        fresh=False,
        run_options={"sandbox": False},
    )
    assert storage.list_runs()[0].run_options == {"sandbox": False}
    assert run.run_options == {"sandbox": False}


def test_run_options_become_resume_arguments_unless_overridden():
    arguments_for = identity.command_line_arguments_for_run_options
    assert arguments_for({"sandbox": False}, []) == ["--no-sandbox"]
    assert arguments_for({"sandbox": False}, ["--sandbox"]) == []
    assert arguments_for({"sandbox": False}, ["--no-sandbox"]) == []
    assert arguments_for({"sandbox": True}, []) == []
    assert arguments_for({}, []) == []


def test_resume_passes_the_saved_no_sandbox_mode_to_run(tmp_path, monkeypatch):
    storage_directory = tmp_path / "storage"
    storage = FileStorage(storage_dir=str(storage_directory))
    procedure_file = tmp_path / "adder.tac"
    procedure_file.write_text("source one")
    identity.begin_command_line_run(
        storage_backend=storage,
        procedure_file=procedure_file,
        procedure_id=PROCEDURE_ID,
        task_name=None,
        inputs={},
        source_text="source one",
        fresh=False,
        run_options={"sandbox": False},
    )
    run_id = storage.list_runs()[0].run_id
    seen = []

    from typer.main import get_command

    run_command = get_command(app).commands["run"]
    monkeypatch.setattr(
        type(run_command),
        "main",
        lambda self, args=None, **_kwargs: seen.append(list(args)) or 0,
    )

    runner = CliRunner()
    runner.invoke(app, ["resume", run_id, "--storage-path", str(storage_directory)])
    runner.invoke(app, ["resume", run_id, "--storage-path", str(storage_directory), "--sandbox"])

    assert "--no-sandbox" in seen[0]
    assert "--no-sandbox" not in seen[1]
    assert "--sandbox" in seen[1]
