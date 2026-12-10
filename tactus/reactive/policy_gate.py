"""
Where a reactive procedure meets its Dogwood policy.

The gate is created empty with the session. The runtime attaches the layered
policy decision point once the policy is installed. Until then, and for a
procedure with no policy, every question is answered with "allowed" and nothing
is recorded.

Three things pass through the gate:
  - event.receive is recorded as each event enters handling (never refused).
  - timer.fire is decided before a timer or silence handler runs; the scheduler
    skips the handler when firing is not allowed.
  - outbox.send is decided at paced dispatch time, and its outcome recorded after
    delivery.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Any, Optional

from tactus.policy.decision_point import PolicyDecision, PolicyEvent
from tactus.policy.layered_decision_point import describe_policy_decision
from tactus.policy.policy_history_pruning import (
    DEFAULT_PRUNE_INTERVAL_SECONDS,
    DEFAULT_SAFETY_MARGIN_SECONDS,
    PolicyHistoryPruner,
)
from tactus.policy.vocabulary import (
    EVENT_ACTION_GROUP,
    EVENT_RECEIVE_ACTION,
    OUTBOX_ACTION_GROUP,
    OUTBOX_SEND_ACTION,
    REQUEST_EVENT_KIND,
    RESPONSE_EVENT_KIND,
    TIMER_ACTION_GROUP,
    TIMER_FIRE_ACTION,
)
from tactus.reactive.outbox_dispatcher import DispatchAuthorization

logger = logging.getLogger(__name__)

TIMER_KIND = "timer"
SILENCE_KIND = "silence"


@dataclass(frozen=True)
class TimerFiringAuthorization:
    allowed: bool
    denying_rule_id: Optional[str] = None
    reason: Optional[str] = None


def text_of(value: Any) -> str:
    return "" if value is None else str(value)


def denying_rule_ids_text(decision: PolicyDecision) -> Optional[str]:
    denying_decisions = decision.denying_layer_decisions or (decision,)
    rule_identifiers = [
        rule_identifier
        for denying_decision in denying_decisions
        for rule_identifier in denying_decision.deciding_rule_identifiers
    ]
    return ", ".join(rule_identifiers) if rule_identifiers else None


def denial_explanation(decision: PolicyDecision) -> str:
    return describe_policy_decision(decision) or decision.denial_message()


class ReactivePolicyGate:
    def __init__(
        self,
        prune_interval_seconds: float = DEFAULT_PRUNE_INTERVAL_SECONDS,
        prune_safety_margin_seconds: float = DEFAULT_SAFETY_MARGIN_SECONDS,
    ):
        self._prune_interval_seconds = prune_interval_seconds
        self._prune_safety_margin_seconds = prune_safety_margin_seconds
        self._layered_decision_point: Optional[Any] = None
        self._pruner: Optional[PolicyHistoryPruner] = None
        self._lock = threading.Lock()

    @property
    def has_policy(self) -> bool:
        return self._layered_decision_point is not None

    @property
    def pruner(self) -> Optional[PolicyHistoryPruner]:
        return self._pruner

    def attach(self, layered_decision_point: Optional[Any]) -> None:
        self.stop_pruning()
        if layered_decision_point is None:
            with self._lock:
                self._layered_decision_point = None
            return
        pruner = PolicyHistoryPruner(
            layered_decision_point,
            interval_seconds=self._prune_interval_seconds,
            safety_margin_seconds=self._prune_safety_margin_seconds,
        )
        pruner.start()
        with self._lock:
            self._layered_decision_point = layered_decision_point
            self._pruner = pruner

    def stop_pruning(self) -> None:
        with self._lock:
            pruner = self._pruner
            self._pruner = None
        if pruner is not None:
            pruner.stop()

    def record_event_receipt(self, event: dict[str, Any]) -> None:
        layered_decision_point = self._layered_decision_point
        if layered_decision_point is None:
            return
        input_arguments = {
            "source": text_of(event.get("source")),
            "kind": text_of(event.get("kind")),
            "id": text_of(event.get("id")),
        }
        try:
            for event_kind in (REQUEST_EVENT_KIND, RESPONSE_EVENT_KIND):
                layered_decision_point.record_outcome(
                    PolicyEvent(
                        kind=event_kind,
                        action_name=EVENT_RECEIVE_ACTION,
                        agent_name="",
                        action_group=EVENT_ACTION_GROUP,
                        input_arguments=input_arguments,
                    )
                )
        except Exception:
            logger.exception("[POLICY] Could not record event.receive")

    def authorize_timer_firing(self, name: str, kind: str = TIMER_KIND) -> TimerFiringAuthorization:
        layered_decision_point = self._layered_decision_point
        if layered_decision_point is None:
            return TimerFiringAuthorization(allowed=True)
        input_arguments = {"name": text_of(name), "kind": kind}
        try:
            decision = layered_decision_point.request(
                PolicyEvent(
                    kind=REQUEST_EVENT_KIND,
                    action_name=TIMER_FIRE_ACTION,
                    agent_name="",
                    action_group=TIMER_ACTION_GROUP,
                    input_arguments=input_arguments,
                )
            )
        except Exception as policy_error:
            logger.exception("[POLICY] Deciding timer.fire failed; not firing")
            return TimerFiringAuthorization(False, None, f"policy failed: {policy_error}")
        if not decision.allowed:
            return TimerFiringAuthorization(
                False, denying_rule_ids_text(decision), denial_explanation(decision)
            )
        self._record_response(TIMER_FIRE_ACTION, TIMER_ACTION_GROUP, input_arguments)
        return TimerFiringAuthorization(allowed=True)

    def authorize_outbox_dispatch(self, message: dict[str, Any]) -> DispatchAuthorization:
        layered_decision_point = self._layered_decision_point
        if layered_decision_point is None:
            return DispatchAuthorization(allowed=True)
        decision = layered_decision_point.request(
            PolicyEvent(
                kind=REQUEST_EVENT_KIND,
                action_name=OUTBOX_SEND_ACTION,
                agent_name="",
                action_group=OUTBOX_ACTION_GROUP,
                input_arguments=self._outbox_input_arguments(message),
            )
        )
        if decision.allowed:
            return DispatchAuthorization(allowed=True)
        return DispatchAuthorization(
            allowed=False,
            denying_rule_id=denying_rule_ids_text(decision),
            reason=denial_explanation(decision),
        )

    def record_outbox_dispatched(self, message: dict[str, Any]) -> None:
        if self._layered_decision_point is None:
            return
        self._record_response(
            OUTBOX_SEND_ACTION, OUTBOX_ACTION_GROUP, self._outbox_input_arguments(message)
        )

    @staticmethod
    def _outbox_input_arguments(message: dict[str, Any]) -> dict[str, Any]:
        return {
            "channel": text_of(message.get("channel")),
            "id": text_of(message.get("id")),
            "to": text_of(message.get("to")),
            "subject": text_of(message.get("subject")),
            "body_length": len(text_of(message.get("body"))),
        }

    def _record_response(
        self, action_name: str, action_group: str, input_arguments: dict[str, Any]
    ) -> None:
        layered_decision_point = self._layered_decision_point
        if layered_decision_point is None:
            return
        try:
            layered_decision_point.record_outcome(
                PolicyEvent(
                    kind=RESPONSE_EVENT_KIND,
                    action_name=action_name,
                    agent_name="",
                    action_group=action_group,
                    input_arguments=input_arguments,
                )
            )
        except Exception:
            logger.exception("[POLICY] Could not record %s", action_name)
