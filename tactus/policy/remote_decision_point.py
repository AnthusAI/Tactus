"""
The decision point the runtime uses inside the Docker sandbox.

It holds no policy and no history. Every request and outcome goes to the
host's policy service through the broker. If the host cannot be reached, or
answers with an error, the request is denied.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any, Callable, Mapping, Optional, Sequence

from tactus.policy.decision_point import (
    PolicyConfigurationError,
    PolicyDecision,
    PolicyEvent,
    RecordedPolicyEvent,
)
from tactus.policy.host_policy_service import (
    INSTALL_OPERATION,
    RECORD_OUTCOME_OPERATION,
    REQUEST_OPERATION,
    policy_decision_from_message,
    policy_event_to_message,
    tool_declaration_to_message,
)
from tactus.policy.vocabulary import PolicyToolDeclaration

logger = logging.getLogger(__name__)

HOST_UNREACHABLE_REASON = "the host's policy could not be reached"

PolicyMessageSender = Callable[[Mapping[str, Any]], Mapping[str, Any]]


def policy_message_sender_through_broker(broker_client: Any) -> PolicyMessageSender:
    def send_policy_message(policy_message: Mapping[str, Any]) -> Mapping[str, Any]:
        answers: list[Mapping[str, Any]] = []
        failures: list[BaseException] = []

        def ask_the_host() -> None:
            try:
                answers.append(asyncio.run(broker_client.policy_request(dict(policy_message))))
            except BaseException as failure:
                failures.append(failure)

        asking_thread = threading.Thread(target=ask_the_host, daemon=True)
        asking_thread.start()
        asking_thread.join()
        if failures:
            raise failures[0]
        return answers[0]

    return send_policy_message


class RemotePolicyDecisionPoint:
    def __init__(
        self,
        send_policy_message: PolicyMessageSender,
        *,
        session: str,
        layers: Sequence[str],
        governed_action_names: Sequence[str],
        principal_identifier: Optional[str] = None,
    ):
        self._send_policy_message = send_policy_message
        self._session = session
        self._layers = list(layers)
        self._governed_action_names = frozenset(governed_action_names)
        self._principal_identifier = principal_identifier
        self._decision_history: list[PolicyDecision] = []

    @property
    def session(self) -> str:
        return self._session

    @property
    def layers(self) -> list[str]:
        return list(self._layers)

    @property
    def layer_decision_points(self) -> list:
        return []

    @property
    def decision_history(self) -> list[PolicyDecision]:
        return self._decision_history

    @property
    def principal_identifier(self) -> Optional[str]:
        return self._principal_identifier

    @property
    def policy_history_journal(self) -> None:
        return None

    @property
    def send_policy_message(self) -> PolicyMessageSender:
        return self._send_policy_message

    def governs_action(self, action_group: str, action_name: str) -> bool:
        return action_name in self._governed_action_names

    def request(self, policy_event: PolicyEvent) -> PolicyDecision:
        try:
            answer = self._send_policy_message(
                {
                    "operation": REQUEST_OPERATION,
                    "session": self._session,
                    "event": policy_event_to_message(policy_event),
                }
            )
        except Exception:
            logger.warning(
                "[POLICY] Could not ask the host about %s", policy_event.action_name, exc_info=True
            )
            answer = {"ok": False, "error": HOST_UNREACHABLE_REASON}
        if answer.get("ok") and isinstance(answer.get("decision"), Mapping):
            decision = policy_decision_from_message(answer["decision"])
        else:
            decision = PolicyDecision(
                allowed=False,
                action_name=policy_event.action_name,
                layer="host",
                reason=str(answer.get("error") or HOST_UNREACHABLE_REASON),
            )
        self._decision_history.append(decision)
        return decision

    def record_outcome(self, policy_event: PolicyEvent) -> None:
        try:
            self._send_policy_message(
                {
                    "operation": RECORD_OUTCOME_OPERATION,
                    "session": self._session,
                    "event": policy_event_to_message(policy_event),
                }
            )
        except Exception:
            logger.warning(
                "[POLICY] Could not report %s %s to the host",
                policy_event.action_name,
                policy_event.kind,
                exc_info=True,
            )

    def restore(self, recorded_events: Sequence[RecordedPolicyEvent]) -> list[str]:
        return []


def install_policy_on_the_host(
    send_policy_message: PolicyMessageSender,
    *,
    author_policy_source: Optional[str],
    author_policy_source_label: str,
    tool_declarations: Sequence[PolicyToolDeclaration],
    agent_names_by_action_name: Mapping[str, Sequence[str]],
    procedure_name: str,
    run_identifier: str,
    call_depth: int,
    procedure_identifier: Optional[str],
    caller_policy_decision_point: Optional[RemotePolicyDecisionPoint],
) -> Optional[RemotePolicyDecisionPoint]:
    try:
        answer = send_policy_message(
            {
                "operation": INSTALL_OPERATION,
                "author_policy_source": author_policy_source,
                "author_policy_source_label": author_policy_source_label,
                "tool_declarations": [
                    tool_declaration_to_message(tool_declaration)
                    for tool_declaration in tool_declarations
                ],
                "agent_names_by_action": {
                    action_name: list(agent_names)
                    for action_name, agent_names in agent_names_by_action_name.items()
                },
                "procedure_name": procedure_name,
                "run_identifier": run_identifier,
                "call_depth": call_depth,
                "procedure_identifier": procedure_identifier,
                "caller_session": (
                    caller_policy_decision_point.session
                    if caller_policy_decision_point is not None
                    else None
                ),
            }
        )
    except Exception as unreachable_host_error:
        raise PolicyConfigurationError(
            [
                f"{HOST_UNREACHABLE_REASON}, so the procedure does not start: {unreachable_host_error}"
            ]
        ) from unreachable_host_error
    if not answer.get("ok"):
        raise PolicyConfigurationError([str(answer.get("error") or HOST_UNREACHABLE_REASON)])
    if not answer.get("session"):
        return None
    return RemotePolicyDecisionPoint(
        send_policy_message,
        session=str(answer["session"]),
        layers=answer.get("layers") or [],
        governed_action_names=answer.get("governed_action_names") or [],
        principal_identifier=answer.get("principal_identifier"),
    )
