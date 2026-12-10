"""A local host for examples/87-short-run-support-agent.tac: events and clock ticks as short runs.

  python examples/short-run/local_host.py send '{"kind": "email", "id": "m-1", "from": "ada@example.org", "subject": "Refund please", "body": "Order A100 arrived broken."}'
  python examples/short-run/local_host.py tick
  python examples/short-run/local_host.py watch --interval 60 < events.jsonl

`send` handles one event. `tick` sends the clock tick that a scheduler such as cron would send.
`watch` reads one JSON event per line from standard input and sends a tick every interval
while it waits. Every run goes through the same lock, so two events that arrive together are
handled one after the other. Add --mock to run without a model.
"""

import argparse
import json
import queue
import sys
import threading
import time
from pathlib import Path

from tactus.adapters.file_storage import FileStorage
from tactus.session import FileSessionLock, ShortRunHost

DEFAULT_PROCEDURE_PATH = Path(__file__).resolve().parent.parent / "87-short-run-support-agent.tac"


def build_host(arguments: argparse.Namespace) -> ShortRunHost:
    storage_directory = Path(arguments.storage)
    return ShortRunHost(
        Path(arguments.procedure),
        FileStorage(storage_dir=str(storage_directory)),
        FileSessionLock(storage_directory / "locks"),
        mock_all_agents=arguments.mock,
    )


def run_event(host: ShortRunHost, session_id: str, event: dict) -> None:
    event.setdefault("now_epoch", int(time.time()))
    outcome = host.handle(session_id, event)
    print(json.dumps(outcome.to_document()), flush=True)


def watch(host: ShortRunHost, session_id: str, interval_seconds: float) -> None:
    pending_lines: "queue.Queue[str | None]" = queue.Queue()

    def read_standard_input() -> None:
        for line in sys.stdin:
            pending_lines.put(line)
        pending_lines.put(None)

    threading.Thread(target=read_standard_input, daemon=True).start()
    while True:
        try:
            line = pending_lines.get(timeout=interval_seconds)
        except queue.Empty:
            run_event(host, session_id, {"kind": "tick"})
            continue
        if line is None:
            return
        if line.strip():
            run_event(host, session_id, json.loads(line))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("command", choices=["send", "tick", "watch"])
    parser.add_argument("event_json", nargs="?", help="The event, for send")
    parser.add_argument("--session", default="support-desk")
    parser.add_argument("--storage", default=".tac/short-run-example")
    parser.add_argument("--procedure", default=str(DEFAULT_PROCEDURE_PATH))
    parser.add_argument("--interval", type=float, default=60.0, help="Seconds between ticks, for watch")
    parser.add_argument("--mock", action="store_true", help="Mock every agent, so no model is called")
    arguments = parser.parse_args()
    host = build_host(arguments)
    if arguments.command == "send":
        run_event(host, arguments.session, json.loads(arguments.event_json))
    elif arguments.command == "tick":
        run_event(host, arguments.session, {"kind": "tick"})
    else:
        watch(host, arguments.session, arguments.interval)


if __name__ == "__main__":
    main()
