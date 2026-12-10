import io
import json
import os
import socket
import stat
import tempfile
import threading
from pathlib import Path

import pytest

from tactus.adapters.memory import MemoryStorage
from tactus.reactive.command_line_runner import run_reactive_from_command_line
from tactus.reactive.jsonl_front_door import deliver_json_lines
from tactus.reactive.running_procedure import RunningReactiveProcedure
from tactus.reactive.unix_socket_front_door import (
    NamedRunAlreadyActiveError,
    NamedRunNotFoundError,
    UnixSocketFrontDoor,
    send_event_to_named_run,
    socket_path_for_name,
)

DESK_SOURCE = """
Inbox { sources = {"email"}, dedupe_by = "id" }
Outbox { channels = { chat = {} } }

On.event "answer" {
    source = "email",
    handle = function(event)
        State.append("handled", event.id)
        Outbox.send { channel = "chat", id = "reply-" .. event.id, to = "ada", body = "hi" }
    end
}

Procedure { mode = "reactive" }
"""


@pytest.fixture
def run_directory(monkeypatch):
    with tempfile.TemporaryDirectory(prefix="tcts") as short_directory:
        monkeypatch.setenv("TACTUS_RUN_DIR", os.path.join(short_directory, "run"))
        yield Path(short_directory) / "run"


@pytest.fixture
def procedure_file(tmp_path):
    procedure_path = tmp_path / "desk.tac"
    procedure_path.write_text(DESK_SOURCE)
    return procedure_path


def test_socket_front_door_delivers_events_and_reports_duplicates(run_directory):
    delivered = []

    def deliver(event):
        if event["id"] in [seen["id"] for seen in delivered]:
            return False
        delivered.append(event)
        return True

    front_door = UnixSocketFrontDoor("desk", deliver).start()
    try:
        first = send_event_to_named_run("desk", '{"source": "email", "id": "m-1"}')
        second = send_event_to_named_run("desk", '{"source": "email", "id": "m-1"}')
        invalid_reply = send_event_to_named_run("desk", "[1, 2]")
    finally:
        front_door.stop()
    assert first == {"accepted": True}
    assert second["accepted"] is False
    assert "error" in invalid_reply
    assert len(delivered) == 1


def test_socket_and_directory_have_private_permissions_and_are_removed_on_stop(run_directory):
    front_door = UnixSocketFrontDoor("desk", lambda event: True).start()
    socket_path = socket_path_for_name("desk")
    assert stat.S_IMODE(socket_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(run_directory.stat().st_mode) == 0o700
    front_door.stop()
    assert not socket_path.exists()


def test_a_loose_run_directory_is_tightened(run_directory):
    run_directory.mkdir(parents=True)
    run_directory.chmod(0o777)
    UnixSocketFrontDoor("desk", lambda event: True).start().stop()
    assert stat.S_IMODE(run_directory.stat().st_mode) == 0o700


def test_a_stale_socket_file_is_replaced(run_directory):
    run_directory.mkdir(parents=True)
    stale_path = socket_path_for_name("desk")
    leftover = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    leftover.bind(str(stale_path))
    leftover.close()
    assert stale_path.exists()
    front_door = UnixSocketFrontDoor("desk", lambda event: True).start()
    try:
        assert send_event_to_named_run("desk", "{}") == {"accepted": True}
    finally:
        front_door.stop()


def test_a_second_run_under_a_live_name_is_refused(run_directory):
    live = UnixSocketFrontDoor("desk", lambda event: True).start()
    try:
        with pytest.raises(NamedRunAlreadyActiveError):
            UnixSocketFrontDoor("desk", lambda event: True).start()
        assert socket_path_for_name("desk").exists()
    finally:
        live.stop()


def test_a_regular_file_at_the_socket_path_is_never_deleted(run_directory):
    run_directory.mkdir(parents=True)
    imposter = socket_path_for_name("desk")
    imposter.write_text("precious")
    with pytest.raises(NamedRunAlreadyActiveError):
        UnixSocketFrontDoor("desk", lambda event: True).start()
    assert imposter.read_text() == "precious"


def test_sending_to_a_name_nobody_listens_on_fails_clearly(run_directory):
    with pytest.raises(NamedRunNotFoundError, match="desk"):
        send_event_to_named_run("desk", "{}")


@pytest.mark.parametrize("bad_name", ["../escape", "a/b", "", "x" * 80, ".hidden"])
def test_run_names_cannot_escape_the_run_directory(run_directory, bad_name):
    with pytest.raises(ValueError):
        socket_path_for_name(bad_name)


def test_send_rejects_text_that_is_not_json(run_directory):
    with pytest.raises(ValueError, match="not valid JSON"):
        send_event_to_named_run("desk", "{nope")


def test_json_lines_skips_blank_and_bad_lines_and_counts_duplicates():
    seen = set()

    def deliver(event):
        if event["id"] in seen:
            return False
        seen.add(event["id"])
        return True

    problems = []
    report = deliver_json_lines(
        ['{"id": "a"}\n', "\n", "not json\n", '{"id": "a"}\n', "[1]\n", '{"id": "b"}\n'],
        deliver,
        problems.append,
    )
    assert (report.accepted_count, report.duplicate_count, report.rejected_count) == (2, 1, 2)
    assert len(problems) == 2


def test_socket_front_door_feeds_a_running_procedure_with_dedupe(run_directory):
    running = RunningReactiveProcedure(source=DESK_SOURCE, procedure_id="desk").start()
    front_door = UnixSocketFrontDoor("desk", running.send).start()
    try:
        send_event_to_named_run("desk", '{"source": "email", "id": "m-1"}')
        send_event_to_named_run("desk", '{"source": "email", "id": "m-1"}')
        running.wait_until_idle()
        rejected = send_event_to_named_run("desk", '{"source": "fax", "id": "m-2"}')
    finally:
        front_door.stop()
    result = running.stop()
    assert result["state"]["handled"] == ["m-1"]
    assert "not declared" in rejected["error"]


def test_events_piped_on_standard_input_are_drained_before_a_clean_stop(procedure_file):
    output = io.StringIO()
    errors = io.StringIO()
    exit_code = run_reactive_from_command_line(
        procedure_file,
        MemoryStorage(),
        events_source="-",
        input_stream=io.StringIO(
            '{"source": "email", "id": "m-1"}\n'
            '{"source": "email", "id": "m-1"}\n'
            "garbage\n"
            '{"source": "email", "id": "m-2"}\n'
        ),
        output_stream=output,
        error_stream=errors,
        install_signal_handlers=False,
    )
    assert exit_code == 0
    sent_ids = sorted(json.loads(line)["id"] for line in output.getvalue().splitlines())
    assert sent_ids == ["reply-m-1", "reply-m-2"]
    assert "accepted: 2, duplicates ignored: 1, rejected: 1" in errors.getvalue()


def test_outbound_messages_are_also_appended_to_a_file(procedure_file, tmp_path):
    outbound_file = tmp_path / "sent.jsonl"
    run_reactive_from_command_line(
        procedure_file,
        MemoryStorage(),
        events_source="-",
        outbound_file=outbound_file,
        input_stream=io.StringIO('{"source": "email", "id": "m-1"}\n'),
        output_stream=io.StringIO(),
        error_stream=io.StringIO(),
        install_signal_handlers=False,
    )
    assert json.loads(outbound_file.read_text().splitlines()[0])["id"] == "reply-m-1"


def test_a_named_run_listens_until_stop_is_requested_then_removes_its_socket(
    run_directory, procedure_file
):
    stop_request = threading.Event()
    errors = io.StringIO()
    exit_codes = []
    runner = threading.Thread(
        target=lambda: exit_codes.append(
            run_reactive_from_command_line(
                procedure_file,
                MemoryStorage(),
                run_name="desk",
                output_stream=io.StringIO(),
                error_stream=errors,
                install_signal_handlers=False,
                stop_request=stop_request,
            )
        )
    )
    runner.start()
    for _ in range(200):
        if socket_path_for_name("desk").exists():
            break
        threading.Event().wait(0.05)
    reply = send_event_to_named_run("desk", '{"source": "email", "id": "m-1"}')
    stop_request.set()
    runner.join(timeout=30)
    assert reply == {"accepted": True}
    assert exit_codes == [0]
    assert not socket_path_for_name("desk").exists()


def test_a_reactive_run_needs_a_front_door(procedure_file):
    errors = io.StringIO()
    exit_code = run_reactive_from_command_line(
        procedure_file, MemoryStorage(), error_stream=errors, install_signal_handlers=False
    )
    assert exit_code == 2
    assert "--name" in errors.getvalue()


def test_piped_run_keeps_standard_output_to_outbound_json_lines(procedure_file, tmp_path):
    import subprocess
    import sys

    event_line = json.dumps({"source": "email", "id": "m-1", "from": "ada@example.org"})
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "tactus.cli.app",
            "run",
            str(procedure_file),
            "--reactive",
            "--events",
            "-",
        ],
        input=event_line + "\n",
        capture_output=True,
        text=True,
        timeout=120,
        env={**os.environ, "TACTUS_RUN_DIR": str(tmp_path)},
    )
    assert completed.returncode == 0
    output_lines = [line for line in completed.stdout.splitlines() if line.strip()]
    assert len(output_lines) == 1
    assert json.loads(output_lines[0])["id"]


def test_a_message_queued_before_a_crash_reaches_the_sink_given_at_start(procedure_file, tmp_path):
    from tactus.adapters.file_storage import FileStorage

    outbox_directory = tmp_path / "reactive" / "crashed-desk"
    outbox_directory.mkdir(parents=True)
    queued_message = {
        "channel": "chat",
        "id": "queued-before-crash",
        "to": "ada@example.org",
        "body": "hello",
    }
    (outbox_directory / "outbox.jsonl").write_text(
        json.dumps({"op": "enqueue", "message": queued_message}) + "\n"
    )
    delivered = []
    delivered_event = threading.Event()

    def collect(message):
        delivered.append(message["id"])
        delivered_event.set()

    running = RunningReactiveProcedure(
        source=DESK_SOURCE,
        procedure_id="crashed-desk",
        run_name="crashed-desk",
        storage_backend=FileStorage(str(tmp_path)),
        on_outbound=collect,
    ).start()
    try:
        assert delivered_event.wait(timeout=10)
    finally:
        running.stop()
    assert delivered == ["queued-before-crash"]
