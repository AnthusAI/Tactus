import asyncio
import sys

import pytest
from typer.testing import CliRunner

from tactus.adapters.channels import (
    is_interactive_terminal,
    load_default_channels,
    should_wait_for_human_in_place,
)
from tactus.adapters.file_storage import FileStorage
from tactus.cli.app import PAUSED_FOR_HUMAN_EXIT_CODE, app

APPROVAL_PROCEDURE = """
function main()
    local approved = Human.approve({message = "Ship it?"})
    return {approved = approved}
end
"""


@pytest.fixture(autouse=True)
def undo_global_event_loop_patching_after_the_test(monkeypatch):
    for module in (asyncio, asyncio.events):
        for attribute_name in ("run", "get_event_loop", "_get_event_loop"):
            if hasattr(module, attribute_name):
                monkeypatch.setattr(module, attribute_name, getattr(module, attribute_name))
    yield


@pytest.fixture
def procedure_file(tmp_path):
    procedure_path = tmp_path / "ask.tac"
    procedure_path.write_text(APPROVAL_PROCEDURE)
    return procedure_path


def run_arguments(procedure_path, storage_directory, *extra):
    return [
        "run",
        str(procedure_path),
        "--no-sandbox",
        "--storage-path",
        str(storage_directory),
        *extra,
    ]


def only_saved_run(storage_directory):
    saved_runs = FileStorage(storage_dir=str(storage_directory)).list_runs()
    assert len(saved_runs) == 1
    return saved_runs[0]


def test_run_without_a_terminal_pauses_and_exits_instead_of_waiting(tmp_path, procedure_file):
    storage_directory = tmp_path / "storage"

    result = CliRunner().invoke(app, run_arguments(procedure_file, storage_directory))

    assert result.exit_code == PAUSED_FOR_HUMAN_EXIT_CODE == 75
    flat_output = " ".join(result.output.split())
    assert "Ship it?" in flat_output
    saved_run = only_saved_run(storage_directory)
    assert saved_run.status == "PAUSED"
    assert saved_run.waiting_request["message"] == "Ship it?"
    assert f"tactus resume {saved_run.run_id}" in flat_output
    procedure_metadata = FileStorage(storage_dir=str(storage_directory)).load_procedure_metadata(
        saved_run.procedure_id
    )
    assert procedure_metadata.status == "WAITING_FOR_HUMAN"


def test_paused_run_resumes_with_an_answer_and_completes(tmp_path, procedure_file):
    storage_directory = tmp_path / "storage"
    runner = CliRunner()
    runner.invoke(app, run_arguments(procedure_file, storage_directory))
    paused_run = only_saved_run(storage_directory)

    resumed = runner.invoke(
        app,
        [
            "resume",
            paused_run.run_id,
            "--storage-path",
            str(storage_directory),
            "--answer",
            "yes",
            "--no-sandbox",
        ],
    )

    assert resumed.exit_code == 0, resumed.output
    finished_run = only_saved_run(storage_directory)
    assert finished_run.status == "COMPLETED"
    assert finished_run.result == {"approved": True}
    assert finished_run.waiting_request is None


def test_answering_a_run_that_waits_on_nothing_is_refused(tmp_path, procedure_file):
    storage_directory = tmp_path / "storage"
    runner = CliRunner()
    runner.invoke(app, run_arguments(procedure_file, storage_directory))
    paused_run = only_saved_run(storage_directory)
    bad_answer = runner.invoke(
        app,
        [
            "resume",
            paused_run.run_id,
            "--storage-path",
            str(storage_directory),
            "--answer",
            "maybe",
        ],
    )
    assert bad_answer.exit_code == 1


def test_interactive_terminal_waits_in_place_unless_told_otherwise(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    assert is_interactive_terminal()
    assert should_wait_for_human_in_place(None) is True
    assert should_wait_for_human_in_place(False) is False


def test_non_interactive_run_pauses_unless_told_to_wait(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    assert not is_interactive_terminal()
    assert should_wait_for_human_in_place(None) is False
    assert should_wait_for_human_in_place(True) is True


def test_terminal_channel_can_be_forced_on_or_off(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    forced_on = load_default_channels(include_terminal_channel=True)
    forced_off = load_default_channels(include_terminal_channel=False)
    assert "cli" in [channel.channel_id for channel in forced_on]
    assert "cli" not in [channel.channel_id for channel in forced_off]


def test_wait_for_human_flag_keeps_the_terminal_channel_without_a_terminal(
    tmp_path, procedure_file, monkeypatch
):
    seen_channel_ids = []
    from tactus.adapters import control_loop

    original_init = control_loop.ControlLoopHandler.__init__

    def recording_init(self, channels, *args, **kwargs):
        seen_channel_ids.extend(channel.channel_id for channel in channels)
        seen_channel_ids.append(f"waits={kwargs.get('wait_for_human_in_place')}")
        original_init(self, channels, *args, **kwargs)
        self.initialize_channels = _stop_before_waiting

    async def _stop_before_waiting():
        raise RuntimeError("stop before waiting")

    monkeypatch.setattr(control_loop.ControlLoopHandler, "__init__", recording_init)
    CliRunner().invoke(app, run_arguments(procedure_file, tmp_path / "storage", "--wait-for-human"))
    assert "cli" in seen_channel_ids
    assert "waits=True" in seen_channel_ids
