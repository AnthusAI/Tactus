"""A local webhook host that embeds the reactive refund desk through tactus.start."""

import argparse
import json
import signal
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Optional

import tactus
from tactus.reactive.rule_matchers import matcher_from_dict

DEFAULT_PROCEDURE_PATH = Path(__file__).resolve().parent.parent / "86-reactive-refund-desk.tac"
MAXIMUM_REQUEST_BODY_BYTES = 64 * 1024


class SerializedRulePrefilter:
    """Decides on the host side which rules would match an event, using serialized matchers."""

    def __init__(self, serialized_rules: list[dict[str, Any]]):
        self._serialized_rules = serialized_rules
        self._matchers_by_rule_name = {
            serialized_rule["rule"]: matcher_from_dict(serialized_rule["matcher"])
            for serialized_rule in serialized_rules
            if serialized_rule["matcher"] is not None
        }

    @classmethod
    def from_running_procedure(cls, running_procedure: Any) -> "SerializedRulePrefilter":
        serialized_rules = [
            {
                "rule": rule.name,
                "source": rule.source,
                "condition_kind": rule.condition_kind,
                "matcher": rule.matcher.to_dict() if rule.matcher is not None else None,
            }
            for rule in running_procedure.session_state.event_rules
        ]
        return cls(serialized_rules)

    def rules_that_would_match(self, event: dict[str, Any]) -> Optional[list[str]]:
        """Return matching rule names, or None when a rule cannot be judged on the host."""
        matching_rule_names = []
        for serialized_rule in self._serialized_rules:
            if serialized_rule["source"] != event.get("source"):
                continue
            rule_name = serialized_rule["rule"]
            if rule_name not in self._matchers_by_rule_name:
                return None
            if self._matchers_by_rule_name[rule_name].matches(event):
                matching_rule_names.append(rule_name)
        return matching_rule_names

    def should_forward(self, event: dict[str, Any], drop_events_no_rule_matches: bool) -> bool:
        if not drop_events_no_rule_matches:
            return True
        matching_rule_names = self.rules_that_would_match(event)
        return matching_rule_names is None or len(matching_rule_names) > 0


class RefundDeskWebhookService:
    """Runs the reactive refund desk and feeds it events posted to a local webhook."""

    def __init__(
        self,
        procedure_path: Path = DEFAULT_PROCEDURE_PATH,
        host: str = "127.0.0.1",
        port: int = 0,
        on_outbound_message: Optional[Callable[[dict[str, Any]], None]] = None,
        drop_events_no_rule_matches: bool = False,
        **tactus_start_options: Any,
    ):
        self._procedure_path = Path(procedure_path)
        self._host = host
        self._port = port
        self._on_outbound_message = on_outbound_message or print_outbound_message_as_json_line
        self._drop_events_no_rule_matches = drop_events_no_rule_matches
        self._tactus_start_options = tactus_start_options
        self._running_procedure: Any = None
        self._prefilter: Optional[SerializedRulePrefilter] = None
        self._http_server: Optional[ThreadingHTTPServer] = None
        self._http_thread: Optional[threading.Thread] = None
        self._is_stopped = False

    @property
    def running_procedure(self) -> Any:
        return self._running_procedure

    @property
    def port(self) -> int:
        return self._http_server.server_address[1]

    def start(self) -> "RefundDeskWebhookService":
        self._running_procedure = tactus.start(
            str(self._procedure_path), **self._tactus_start_options
        )
        self._running_procedure.on_outbound(self._on_outbound_message)
        self._prefilter = SerializedRulePrefilter.from_running_procedure(self._running_procedure)
        self._http_server = ThreadingHTTPServer(
            (self._host, self._port), self._build_request_handler_class()
        )
        self._http_thread = threading.Thread(
            target=self._http_server.serve_forever, name="refund-desk-webhook", daemon=True
        )
        self._http_thread.start()
        return self

    def stop(self) -> Optional[dict[str, Any]]:
        if self._is_stopped:
            return None
        self._is_stopped = True
        if self._http_server is not None:
            self._http_server.shutdown()
            self._http_server.server_close()
        if self._http_thread is not None:
            self._http_thread.join(timeout=5.0)
        return self._running_procedure.stop()

    def forward_webhook_payload(self, payload: Any) -> tuple[int, dict[str, Any]]:
        if not isinstance(payload, dict):
            return 400, {"error": "The webhook payload must be a JSON object"}
        if not self._prefilter.should_forward(payload, self._drop_events_no_rule_matches):
            return 200, {"forwarded": False, "reason": "no rule would match this event"}
        try:
            was_accepted = self._running_procedure.send(payload)
        except (ValueError, TypeError) as invalid_event_error:
            return 422, {"error": str(invalid_event_error)}
        return 202, {"forwarded": True, "accepted": was_accepted}

    def _build_request_handler_class(self) -> type:
        service = self

        class WebhookRequestHandler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                if self.path != "/events":
                    self._respond(404, {"error": "Not found"})
                    return
                declared_length = int(self.headers.get("Content-Length", "0"))
                if declared_length > MAXIMUM_REQUEST_BODY_BYTES:
                    self._respond(413, {"error": "The request body is too large"})
                    return
                try:
                    payload = json.loads(self.rfile.read(declared_length) or b"null")
                except json.JSONDecodeError:
                    self._respond(400, {"error": "The request body is not valid JSON"})
                    return
                status_code, response_body = service.forward_webhook_payload(payload)
                self._respond(status_code, response_body)

            def do_GET(self) -> None:
                if self.path != "/health":
                    self._respond(404, {"error": "Not found"})
                    return
                self._respond(
                    200,
                    {
                        "running": service.running_procedure.is_running(),
                        "queued_outbound": service.running_procedure.queued_outbound_count(),
                    },
                )

            def _respond(self, status_code: int, response_body: dict[str, Any]) -> None:
                encoded_body = json.dumps(response_body).encode("utf-8")
                self.send_response(status_code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded_body)))
                self.end_headers()
                self.wfile.write(encoded_body)

            def log_message(self, format: str, *arguments: Any) -> None:
                return

        return WebhookRequestHandler


def print_outbound_message_as_json_line(outbound_message: dict[str, Any]) -> None:
    print(json.dumps({"outbound": outbound_message}), flush=True)


def run_until_signalled(service: RefundDeskWebhookService) -> int:
    shutdown_requested = threading.Event()
    for signal_number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signal_number, lambda *_signal_details: shutdown_requested.set())
    service.start()
    print(json.dumps({"listening": {"port": service.port}}), flush=True)
    shutdown_requested.wait()
    service.stop()
    print(json.dumps({"stopped": True}), flush=True)
    return 0


def main(arguments: Optional[list[str]] = None) -> int:
    argument_parser = argparse.ArgumentParser(description=__doc__)
    argument_parser.add_argument("--procedure", type=Path, default=DEFAULT_PROCEDURE_PATH)
    argument_parser.add_argument("--host", default="127.0.0.1")
    argument_parser.add_argument("--port", type=int, default=8086)
    argument_parser.add_argument("--drop-unmatched-events", action="store_true")
    parsed_arguments = argument_parser.parse_args(arguments)
    service = RefundDeskWebhookService(
        procedure_path=parsed_arguments.procedure,
        host=parsed_arguments.host,
        port=parsed_arguments.port,
        drop_events_no_rule_matches=parsed_arguments.drop_unmatched_events,
    )
    return run_until_signalled(service)


if __name__ == "__main__":
    sys.exit(main())
