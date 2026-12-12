"""
Single-use decision tickets for calls that reach the host through the broker.

When the host decides policy, the broker does not trust a caller to have asked
first. A caller asks through policy.request, and an allow answer carries a
ticket bound to the broker method and to a hash of the call's arguments. The
broker method presents the ticket, the broker checks the binding, consumes the
ticket, and records the outcome itself.
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional

logger = logging.getLogger(__name__)

TICKET_LIFETIME_SECONDS = 60.0

TICKETED_BROKER_METHODS = ("llm.chat", "mcp.call_tool", "mcp.list_tools", "tool.call")


def ticket_binding_for(method: str, params: Mapping[str, Any]) -> dict[str, Any]:
    if method == "llm.chat":
        return {"provider": params.get("provider") or "openai", "model": params.get("model")}
    if method == "mcp.call_tool":
        return {
            "server": params.get("server"),
            "name": params.get("name"),
            "args": params.get("args") or {},
        }
    if method == "mcp.list_tools":
        return {"server": params.get("server")}
    if method == "tool.call":
        return {"name": params.get("name"), "args": params.get("args") or {}}
    return {}


def arguments_hash_for(method: str, params: Mapping[str, Any]) -> str:
    canonical_text = json.dumps(
        ticket_binding_for(method, params), sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.sha256(canonical_text.encode("utf-8")).hexdigest()


@dataclass
class BrokerTicket:
    identifier: str
    method: str
    arguments_hash: str
    expires_at: float
    session: Optional[str] = None
    event_message: Optional[dict[str, Any]] = None


@dataclass
class BrokerTicketLedger:
    lifetime_seconds: float = TICKET_LIFETIME_SECONDS
    clock: Callable[[], float] = time.monotonic
    _tickets: dict[str, BrokerTicket] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def issue(
        self,
        method: str,
        arguments_hash: str,
        *,
        session: Optional[str] = None,
        event_message: Optional[dict[str, Any]] = None,
    ) -> BrokerTicket:
        ticket = BrokerTicket(
            identifier=secrets.token_urlsafe(24),
            method=method,
            arguments_hash=arguments_hash,
            expires_at=self.clock() + self.lifetime_seconds,
            session=session,
            event_message=event_message,
        )
        with self._lock:
            self._discard_expired()
            self._tickets[ticket.identifier] = ticket
        return ticket

    def consume(
        self, ticket_identifier: Any, method: str, arguments_hash: str
    ) -> Optional[BrokerTicket]:
        if not isinstance(ticket_identifier, str) or not ticket_identifier:
            return None
        with self._lock:
            ticket = self._tickets.pop(ticket_identifier, None)
        if ticket is None or ticket.expires_at < self.clock():
            return None
        if ticket.method != method or ticket.arguments_hash != arguments_hash:
            return None
        return ticket

    def _discard_expired(self) -> None:
        now = self.clock()
        for identifier in [i for i, t in self._tickets.items() if t.expires_at < now]:
            del self._tickets[identifier]


def outcome_event_message_for(
    ticket: BrokerTicket, terminal_event: Optional[Mapping[str, Any]]
) -> Optional[dict[str, Any]]:
    if ticket.event_message is None:
        return None
    succeeded = isinstance(terminal_event, Mapping) and terminal_event.get("event") == "done"
    outcome_event = dict(ticket.event_message)
    outcome_event["kind"] = "response" if succeeded else "error"
    output_values: dict[str, Any] = {}
    if succeeded and ticket.method == "llm.chat":
        usage = (terminal_event.get("data") or {}).get("usage") or {}
        output_values = {
            "input_tokens": int(usage.get("prompt_tokens") or 0),
            "output_tokens": int(usage.get("completion_tokens") or 0),
        }
    outcome_event["output_values"] = output_values
    return outcome_event


class HostPolicyTicketGate:
    def __init__(
        self,
        policy_handler: Callable[[dict], dict],
        ledger: Optional[BrokerTicketLedger] = None,
    ):
        self._policy_handler = policy_handler
        self.ledger = ledger or BrokerTicketLedger()

    def answer_policy_request(self, params: Any) -> dict[str, Any]:
        policy_message = params.get("message") if isinstance(params, dict) else None
        if not isinstance(policy_message, dict):
            return {"ok": False, "error": "params.message must be an object"}
        policy_answer = self._policy_handler(policy_message)
        ticket_request = policy_message.get("ticket_for")
        if not isinstance(ticket_request, dict):
            return policy_answer
        ticketed_method = ticket_request.get("method")
        arguments_hash = ticket_request.get("arguments_hash")
        decision = policy_answer.get("decision")
        decision_allows = isinstance(decision, dict) and decision.get("allowed") is True
        if (
            not policy_answer.get("ok")
            or not decision_allows
            or ticketed_method not in TICKETED_BROKER_METHODS
            or not isinstance(arguments_hash, str)
        ):
            return policy_answer
        ticket = self.ledger.issue(
            ticketed_method,
            arguments_hash,
            session=policy_answer.get("session"),
            event_message=policy_message.get("event"),
        )
        return {**policy_answer, "ticket": ticket.identifier}

    def redeem(
        self, method: str, params: Mapping[str, Any]
    ) -> tuple[Optional[dict[str, Any]], Optional[BrokerTicket]]:
        if method not in TICKETED_BROKER_METHODS:
            return None, None
        ticket = self.ledger.consume(
            params.get("ticket"), method, arguments_hash_for(method, params)
        )
        if ticket is None:
            return {
                "type": "PolicyTicketRequired",
                "message": (
                    f"{method} needs a valid single-use policy ticket for exactly these arguments"
                ),
            }, None
        return None, ticket

    def record_outcome(
        self, ticket: Optional[BrokerTicket], terminal_event: Optional[Mapping[str, Any]]
    ) -> None:
        if ticket is None:
            return
        outcome_event = outcome_event_message_for(ticket, terminal_event)
        if outcome_event is None:
            return
        try:
            self._policy_handler(
                {
                    "operation": "record_outcome",
                    "session": ticket.session,
                    "event": outcome_event,
                    "recorded_by_broker": True,
                }
            )
        except Exception:
            logger.warning("[BROKER] Could not record the outcome of %s", ticket.method)
