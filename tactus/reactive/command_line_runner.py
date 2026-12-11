"""Runs a reactive procedure from the command line through its local front doors."""

import json
import signal
import sys
import threading
from pathlib import Path
from typing import Any, Optional, TextIO

from tactus.reactive.jsonl_front_door import deliver_json_lines
from tactus.reactive.outbound_sinks import FileAppendOutboundSink
from tactus.reactive.running_procedure import RunningReactiveProcedure
from tactus.reactive.unix_socket_front_door import (
    NamedRunAlreadyActiveError,
    UnixSocketFrontDoor,
)

EVENTS_FROM_STANDARD_INPUT = "-"
STOP_POLL_SECONDS = 0.2
EVENT_DRAIN_TIMEOUT_SECONDS = 24 * 3600.0


def run_reactive_from_command_line(
    procedure_file: Path,
    storage_backend: Any,
    run_name: Optional[str] = None,
    events_source: Optional[str] = None,
    outbound_file: Optional[Path] = None,
    input_stream: Optional[TextIO] = None,
    output_stream: Optional[TextIO] = None,
    error_stream: Optional[TextIO] = None,
    install_signal_handlers: bool = True,
    stop_request: Optional[threading.Event] = None,
    **running_procedure_options: Any,
) -> int:
    """Start the procedure, feed it through the requested front doors and stop it cleanly."""
    input_stream = input_stream or sys.stdin
    output_stream = output_stream or sys.stdout
    error_stream = error_stream or sys.stderr
    if run_name is None and events_source is None:
        print("A reactive run needs --name NAME, --events -, or both.", file=error_stream)
        return 2
    if events_source not in (None, EVENTS_FROM_STANDARD_INPUT):
        print("--events only accepts '-' (standard input).", file=error_stream)
        return 2

    stop_request = stop_request or threading.Event()
    if install_signal_handlers:
        install_stop_signal_handlers(
            stop_request, interrupt_blocked_input=events_source == EVENTS_FROM_STANDARD_INPUT
        )

    from tactus.core.resume_binding import default_procedure_id_for_file

    procedure_id = run_name or default_procedure_id_for_file(procedure_file)
    running = _start_procedure(
        procedure_file,
        procedure_id,
        storage_backend,
        run_name,
        error_stream,
        running_procedure_options,
        outbound_file,
        output_stream,
    )
    if running is None:
        return 1

    socket_front_door = None
    if run_name is not None:
        try:
            socket_front_door = UnixSocketFrontDoor(run_name, running.send).start()
        except (NamedRunAlreadyActiveError, ValueError, OSError) as front_door_error:
            print(f"Cannot listen for run '{run_name}': {front_door_error}", file=error_stream)
            running.stop()
            return 1
        print(f"Listening on {socket_front_door.socket_path}", file=error_stream)

    try:
        if events_source == EVENTS_FROM_STANDARD_INPUT:
            _feed_standard_input_then_drain(running, input_stream, error_stream, stop_request)
        else:
            _wait_for_stop_request(running, stop_request)
    finally:
        if socket_front_door is not None:
            socket_front_door.stop()
        running.outbox_dispatcher.dispatch_due_messages()
        queued_message_count = running.queued_outbound_count()
        running.stop()
    if queued_message_count:
        print(
            f"{queued_message_count} outbound message(s) are still queued and were not sent.",
            file=error_stream,
        )
    return 0


def install_stop_signal_handlers(
    stop_request: threading.Event, interrupt_blocked_input: bool = False
) -> None:
    if threading.current_thread() is not threading.main_thread():
        return

    def request_graceful_stop(signal_number: int, frame: Any) -> None:
        stop_request.set()
        if interrupt_blocked_input:
            raise KeyboardInterrupt

    signal.signal(signal.SIGINT, request_graceful_stop)
    signal.signal(signal.SIGTERM, request_graceful_stop)


def _start_procedure(
    procedure_file: Path,
    procedure_id: str,
    storage_backend: Any,
    run_name: Optional[str],
    error_stream: TextIO,
    running_procedure_options: dict[str, Any],
    outbound_file: Optional[Path],
    output_stream: TextIO,
) -> Optional[RunningReactiveProcedure]:
    running = RunningReactiveProcedure(
        source=procedure_file.read_text(encoding="utf-8"),
        procedure_id=procedure_id,
        source_file_path=str(procedure_file.resolve()),
        storage_backend=storage_backend,
        run_name=run_name,
        **running_procedure_options,
    )
    _attach_outbound_sinks(running, outbound_file, output_stream)
    try:
        return running.start()
    except (RuntimeError, TimeoutError) as start_error:
        print(f"Could not start the reactive procedure: {start_error}", file=error_stream)
        running.stop(timeout_seconds=5.0)
        return None


def _attach_outbound_sinks(
    running: RunningReactiveProcedure,
    outbound_file: Optional[Path],
    output_stream: TextIO,
) -> None:
    def print_outbound_message(message: dict[str, Any]) -> None:
        print(json.dumps(message, default=str), file=output_stream, flush=True)

    running.on_outbound(print_outbound_message)
    if outbound_file is not None:
        running.on_outbound(FileAppendOutboundSink(outbound_file))


def _feed_standard_input_then_drain(
    running: RunningReactiveProcedure,
    input_stream: TextIO,
    error_stream: TextIO,
    stop_request: threading.Event,
) -> None:
    def lines_until_stop_requested():
        for input_line in input_stream:
            if stop_request.is_set():
                return
            yield input_line

    try:
        delivery_report = deliver_json_lines(
            lines_until_stop_requested(),
            running.send,
            report_problem=lambda problem_text: print(
                f"Skipped event on {problem_text}", file=error_stream
            ),
        )
    except KeyboardInterrupt:
        return
    running.wait_until_idle(timeout_seconds=EVENT_DRAIN_TIMEOUT_SECONDS)
    if running.paused_status is not None:
        print(
            f"A handler is paused ({running.paused_status}); stopping without finishing it.",
            file=error_stream,
        )
    print(
        f"Events accepted: {delivery_report.accepted_count}, "
        f"duplicates ignored: {delivery_report.duplicate_count}, "
        f"rejected: {delivery_report.rejected_count}",
        file=error_stream,
    )


def _wait_for_stop_request(
    running: RunningReactiveProcedure, stop_request: threading.Event
) -> None:
    while not stop_request.wait(timeout=STOP_POLL_SECONDS):
        if not running.is_running() and running.paused_status is None:
            return
