"""Local places an outbound message can be delivered: the log, a file, or a callback."""

import json
import logging
import threading
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)

OutboundSink = Callable[[dict[str, Any]], None]


def log_outbound_sink(message: dict[str, Any]) -> None:
    logger.info("Outbound message on channel %s: %s", message.get("channel"), json.dumps(message))


class FileAppendOutboundSink:
    """Appends each dispatched message to a file as one JSON line."""

    def __init__(self, destination_path: Path):
        self.destination_path = Path(destination_path)
        self._lock = threading.Lock()

    def __call__(self, message: dict[str, Any]) -> None:
        with self._lock:
            self.destination_path.parent.mkdir(parents=True, exist_ok=True)
            with self.destination_path.open("a", encoding="utf-8") as destination_file:
                destination_file.write(json.dumps(message, default=str) + "\n")
