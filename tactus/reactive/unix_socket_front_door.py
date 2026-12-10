"""Delivers events to a named reactive procedure over a local Unix domain socket."""

import json
import logging
import os
import re
import socket
import stat
import threading
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

RUN_DIRECTORY_ENVIRONMENT_VARIABLE = "TACTUS_RUN_DIR"
DEFAULT_RUN_DIRECTORY = "~/.tactus/run"
VALID_RUN_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
MAXIMUM_REQUEST_BYTES = 1_000_000
ACCEPT_POLL_SECONDS = 0.2
CLIENT_TIMEOUT_SECONDS = 10.0

EventDeliverer = Callable[[dict[str, Any]], bool]


class NamedRunAlreadyActiveError(RuntimeError):
    """Another live process is already listening under this name."""


class NamedRunNotFoundError(RuntimeError):
    """Nothing is listening under this name."""


def run_directory() -> Path:
    configured_directory = os.environ.get(RUN_DIRECTORY_ENVIRONMENT_VARIABLE)
    return Path(configured_directory or DEFAULT_RUN_DIRECTORY).expanduser()


def socket_path_for_name(run_name: str) -> Path:
    if not VALID_RUN_NAME.match(run_name):
        raise ValueError(
            f"Invalid run name {run_name!r}: use letters, digits, '.', '_' or '-' (at most 64)."
        )
    return run_directory() / f"{run_name}.sock"


def ensure_private_run_directory(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    current_mode = stat.S_IMODE(directory.stat().st_mode)
    if current_mode & 0o077:
        directory.chmod(0o700)


def socket_has_live_listener(socket_path: Path) -> bool:
    probe_socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe_socket.settimeout(1.0)
    try:
        probe_socket.connect(str(socket_path))
        return True
    except (ConnectionRefusedError, FileNotFoundError):
        return False
    except OSError:
        return False
    finally:
        probe_socket.close()


def remove_stale_socket(socket_path: Path) -> None:
    if not socket_path.exists() and not socket_path.is_symlink():
        return
    if not stat.S_ISSOCK(socket_path.lstat().st_mode):
        raise NamedRunAlreadyActiveError(f"{socket_path} exists and is not a socket")
    if socket_has_live_listener(socket_path):
        raise NamedRunAlreadyActiveError(f"A run is already listening at {socket_path}")
    socket_path.unlink()


class UnixSocketFrontDoor:
    """Accepts one JSON event per connection and replies with one JSON line."""

    def __init__(self, run_name: str, deliver_event: EventDeliverer):
        self.socket_path = socket_path_for_name(run_name)
        self._deliver_event = deliver_event
        self._listening_socket: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._stop_requested = threading.Event()

    def start(self) -> "UnixSocketFrontDoor":
        ensure_private_run_directory(self.socket_path.parent)
        remove_stale_socket(self.socket_path)
        previous_umask = os.umask(0o177)
        try:
            listening_socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            listening_socket.bind(str(self.socket_path))
        finally:
            os.umask(previous_umask)
        self.socket_path.chmod(0o600)
        listening_socket.listen(16)
        listening_socket.settimeout(ACCEPT_POLL_SECONDS)
        self._listening_socket = listening_socket
        self._thread = threading.Thread(
            target=self._accept_until_stopped, name="reactive-socket-front-door", daemon=True
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop_requested.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
        if self._listening_socket is not None:
            self._listening_socket.close()
            self._listening_socket = None
        try:
            self.socket_path.unlink()
        except FileNotFoundError:
            pass

    def _accept_until_stopped(self) -> None:
        while not self._stop_requested.is_set():
            try:
                connection, _ = self._listening_socket.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with connection:
                self._serve_connection(connection)

    def _serve_connection(self, connection: socket.socket) -> None:
        connection.settimeout(CLIENT_TIMEOUT_SECONDS)
        try:
            request_bytes = read_line_bytes(connection)
            reply = self._reply_for_request(request_bytes)
        except (OSError, ValueError) as connection_error:
            reply = {"error": str(connection_error)}
        try:
            connection.sendall((json.dumps(reply) + "\n").encode("utf-8"))
        except OSError:
            logger.debug("Client left before the reply was sent")

    def _reply_for_request(self, request_bytes: bytes) -> dict[str, Any]:
        try:
            event = json.loads(request_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as parse_error:
            return {"error": f"The event is not valid JSON: {parse_error}"}
        if not isinstance(event, dict):
            return {"error": "The event must be a JSON object"}
        try:
            was_accepted = self._deliver_event(event)
        except (TypeError, ValueError) as rejected_event_error:
            return {"error": str(rejected_event_error)}
        if was_accepted:
            return {"accepted": True}
        return {"accepted": False, "reason": "duplicate or stopping"}


def read_line_bytes(connection: socket.socket) -> bytes:
    received = bytearray()
    while b"\n" not in received:
        chunk = connection.recv(65536)
        if not chunk:
            break
        received.extend(chunk)
        if len(received) > MAXIMUM_REQUEST_BYTES:
            raise ValueError("The request is too large")
    return bytes(received).split(b"\n", 1)[0]


def send_event_to_named_run(run_name: str, event_json_text: str) -> dict[str, Any]:
    """Deliver one JSON event to the run listening under this name and return its reply."""
    try:
        json.loads(event_json_text)
    except json.JSONDecodeError as parse_error:
        raise ValueError(f"The event is not valid JSON: {parse_error}") from parse_error
    socket_path = socket_path_for_name(run_name)
    client_socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client_socket.settimeout(CLIENT_TIMEOUT_SECONDS)
    try:
        client_socket.connect(str(socket_path))
    except (ConnectionRefusedError, FileNotFoundError) as connect_error:
        raise NamedRunNotFoundError(
            f"No run named '{run_name}' is listening (looked for {socket_path})"
        ) from connect_error
    with client_socket:
        client_socket.sendall(event_json_text.strip().replace("\n", " ").encode("utf-8") + b"\n")
        reply_bytes = read_line_bytes(client_socket)
    return json.loads(reply_bytes.decode("utf-8"))
