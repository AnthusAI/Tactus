"""
Combines one decision point per policy layer into the single decision point
that call sites use.

Every layer sees every event, including requests another layer has already
denied, so each layer's temporal rules read the same history. An action is
allowed only when every layer present allows it. The layers are never merged
into one rule set: a permit in one layer must not widen what another allows.
"""

from __future__ import annotations

import dataclasses
import logging
from typing import Any, Callable, Optional, Sequence

from tactus.policy.vocabulary import (
    COMMAND_ACTION_GROUP,
    OPERATOR_POLICY_LAYER,
    POLICY_NAMESPACE,
    PYTHON_FUNCTION_ACTION_GROUP,
)
from tactus.policy.decision_point import (
    PolicyDecision,
    PolicyDecisionPoint,
    PolicyEvent,
    RecordedPolicyEvent,
)

logger = logging.getLogger(__name__)


def combined_policy_decision(
    action_name: str, layer_decisions: Sequence[PolicyDecision]
) -> PolicyDecision:
    denying_layer_decisions = [
        layer_decision for layer_decision in layer_decisions if not layer_decision.allowed
    ]
    deciding_layer_decisions = denying_layer_decisions or list(layer_decisions)
    return PolicyDecision(
        allowed=not denying_layer_decisions,
        action_name=action_name,
        layer=", ".join(layer_decision.layer for layer_decision in deciding_layer_decisions),
        deciding_rule_identifiers=tuple(
            rule_identifier
            for layer_decision in deciding_layer_decisions
            for rule_identifier in layer_decision.deciding_rule_identifiers
        ),
        deciding_rule_descriptions=tuple(
            rule_description
            for layer_decision in deciding_layer_decisions
            for rule_description in (
                list(layer_decision.deciding_rule_descriptions)
                + [""]
                * (
                    len(layer_decision.deciding_rule_identifiers)
                    - len(layer_decision.deciding_rule_descriptions)
                )
            )
        ),
        reason="; ".join(
            layer_decision.reason
            for layer_decision in deciding_layer_decisions
            if layer_decision.reason
        ),
        layer_decisions=tuple(layer_decisions),
    )


def describe_policy_decision(decision: PolicyDecision) -> str:
    return "; ".join(
        f"{layer_decision.layer}: {layer_decision.explanation}"
        for layer_decision in (decision.denying_layer_decisions or decision.layer_decisions)
    )


class LayeredPolicyDecisionPoint:
    def __init__(
        self,
        decision_points_by_layer_in_reporting_order: Sequence[tuple[str, PolicyDecisionPoint]],
        *,
        event_sink: Optional[Callable[[Any], None]] = None,
        procedure_identifier_for_events: Optional[str] = None,
        principal_identifier: Optional[str] = None,
        procedure_name_for_events: Optional[str] = None,
        call_depth_for_events: Optional[int] = None,
        shared_decision_history: Optional[list[PolicyDecision]] = None,
        policy_history_journal: Optional[Any] = None,
    ):
        if not decision_points_by_layer_in_reporting_order:
            raise ValueError("A layered policy decision point needs at least one layer")
        self._decision_points_by_layer = list(decision_points_by_layer_in_reporting_order)
        self._event_sink = event_sink
        self._procedure_identifier_for_events = procedure_identifier_for_events
        self._principal_identifier = principal_identifier
        self._procedure_name_for_events = procedure_name_for_events
        self._call_depth_for_events = call_depth_for_events
        self._decision_history: list[PolicyDecision] = (
            shared_decision_history if shared_decision_history is not None else []
        )
        self._policy_history_journal = policy_history_journal

    @property
    def layers(self) -> list[str]:
        return [layer for layer, _ in self._decision_points_by_layer]

    @property
    def layer_decision_points(self) -> list[tuple[str, PolicyDecisionPoint]]:
        return list(self._decision_points_by_layer)

    @property
    def decision_history(self) -> list[PolicyDecision]:
        return self._decision_history

    @property
    def principal_identifier(self) -> Optional[str]:
        return self._principal_identifier

    @property
    def policy_history_journal(self) -> Optional[Any]:
        return self._policy_history_journal

    def _append_to_policy_history_journal(
        self,
        policy_event: PolicyEvent,
        verdicts_by_layer: dict[str, str],
        deciding_rules_by_layer: Optional[dict[str, list[str]]] = None,
    ) -> None:
        if self._policy_history_journal is None:
            return
        self._policy_history_journal.append_policy_event(
            policy_event, verdicts_by_layer, deciding_rules_by_layer=deciding_rules_by_layer or {}
        )

    def _with_calling_procedure(self, policy_event: PolicyEvent) -> PolicyEvent:
        if self._procedure_name_for_events is None and self._call_depth_for_events is None:
            return policy_event
        return dataclasses.replace(
            policy_event,
            procedure_name=(
                policy_event.procedure_name
                if policy_event.procedure_name is not None
                else self._procedure_name_for_events
            ),
            call_depth=(
                policy_event.call_depth
                if policy_event.call_depth is not None
                else self._call_depth_for_events
            ),
        )

    def decision_point_for_layer(self, layer: str) -> Optional[PolicyDecisionPoint]:
        for candidate_layer, decision_point in self._decision_points_by_layer:
            if candidate_layer == layer:
                return decision_point
        return None

    def governs_action(self, action_group: str, action_name: str) -> bool:
        return any(
            decision_point.governs_action(action_group, action_name)
            for _, decision_point in self._decision_points_by_layer
        )

    def request(self, policy_event: PolicyEvent) -> PolicyDecision:
        policy_event = self._with_calling_procedure(policy_event)
        layer_decisions = [
            self._layer_decision(layer, decision_point, policy_event)
            for layer, decision_point in self._decision_points_by_layer
            if decision_point.governs_action(policy_event.action_group, policy_event.action_name)
        ]
        missing_operator_permit = self._decision_for_missing_operator_permit(policy_event)
        if missing_operator_permit is not None:
            layer_decisions.insert(0, missing_operator_permit)
        decision = combined_policy_decision(policy_event.action_name, layer_decisions)
        try:
            self._append_to_policy_history_journal(
                policy_event,
                {
                    layer_decision.layer: layer_decision.verdict
                    for layer_decision in layer_decisions
                },
                {
                    layer_decision.layer: list(layer_decision.deciding_rule_identifiers)
                    for layer_decision in layer_decisions
                    if layer_decision.deciding_rule_identifiers
                },
            )
        except Exception:
            logger.exception(
                "[POLICY] Could not save the policy history for %s", policy_event.action_name
            )
            decision = dataclasses.replace(
                decision,
                allowed=False,
                deciding_rule_identifiers=(),
                deciding_rule_descriptions=(),
                reason="the policy history could not be saved",
                layer_decisions=(),
            )
        self._decision_history.append(decision)
        self._emit_decision_event(policy_event, decision)
        return decision

    def _action_groups_of(self, action_name: str) -> set[str]:
        action_groups: set[str] = set()
        for _, decision_point in self._decision_points_by_layer:
            action_groups_of = getattr(decision_point, "action_groups_of", None)
            if action_groups_of is None:
                continue
            try:
                action_groups.update(action_groups_of(action_name))
            except KeyError:
                continue
        return action_groups

    def _decision_for_missing_operator_permit(
        self, policy_event: PolicyEvent
    ) -> Optional[PolicyDecision]:
        if OPERATOR_POLICY_LAYER in self.layers:
            return None
        action_groups = self._action_groups_of(policy_event.action_name)
        if COMMAND_ACTION_GROUP in action_groups:
            what_the_action_runs = "a program"
        elif PYTHON_FUNCTION_ACTION_GROUP in action_groups:
            what_the_action_runs = "a Python function"
        else:
            return None
        return PolicyDecision(
            allowed=False,
            action_name=policy_event.action_name,
            layer=OPERATOR_POLICY_LAYER,
            reason=(
                f'no operator policy permits {POLICY_NAMESPACE}::Action::"'
                f'{policy_event.action_name}", which runs {what_the_action_runs}'
            ),
        )

    def _layer_decision(
        self, layer: str, decision_point: PolicyDecisionPoint, policy_event: PolicyEvent
    ) -> PolicyDecision:
        try:
            layer_decision = decision_point.request(policy_event)
        except Exception:
            logger.exception(
                "[POLICY] The %s layer raised deciding %s", layer, policy_event.action_name
            )
            return PolicyDecision(
                allowed=False,
                action_name=policy_event.action_name,
                layer=layer,
                reason="the policy engine could not reach a decision",
            )
        if layer_decision.layer != layer:
            layer_decision = dataclasses.replace(layer_decision, layer=layer)
        return layer_decision

    def record_outcome(self, policy_event: PolicyEvent) -> None:
        policy_event = self._with_calling_procedure(policy_event)
        for layer, decision_point in self._decision_points_by_layer:
            if not decision_point.governs_action(
                policy_event.action_group, policy_event.action_name
            ):
                continue
            try:
                decision_point.record_outcome(policy_event)
            except Exception:
                logger.warning(
                    "[POLICY] The %s layer could not add %s %s to its history",
                    layer,
                    policy_event.action_name,
                    policy_event.kind,
                    exc_info=True,
                )
        try:
            self._append_to_policy_history_journal(policy_event, {})
        except Exception:
            logger.warning(
                "[POLICY] Could not save %s %s to the policy history",
                policy_event.action_name,
                policy_event.kind,
                exc_info=True,
            )
        self._emit_history_event(policy_event)

    def restore(self, recorded_events: Sequence[RecordedPolicyEvent]) -> list[str]:
        verdict_mismatches = []
        for layer, decision_point in self._decision_points_by_layer:
            events_with_this_layers_verdicts = [
                dataclasses.replace(
                    recorded_event,
                    recorded_verdict=recorded_event.recorded_verdicts_by_layer.get(layer),
                )
                for recorded_event in recorded_events
            ]
            verdict_mismatches.extend(
                f"{layer}: {verdict_mismatch}"
                for verdict_mismatch in decision_point.restore(events_with_this_layers_verdicts)
            )
        return verdict_mismatches

    def _emit_decision_event(self, policy_event: PolicyEvent, decision: PolicyDecision) -> None:
        explanation = describe_policy_decision(decision)
        logger.log(
            logging.DEBUG if decision.allowed else logging.INFO,
            "[POLICY] %s %s requested by %s (%s)",
            decision.verdict,
            policy_event.action_name,
            requester_description_of(policy_event),
            explanation,
        )
        if self._event_sink is None:
            return
        from tactus.protocols.models import PolicyDecisionEvent, PolicyLayerDecision

        self._send_event(
            PolicyDecisionEvent(
                layer=decision.layer,
                action_group=policy_event.action_group,
                action_name=policy_event.action_name,
                agent_name=policy_event.agent_name,
                verdict=decision.verdict,
                deciding_rules=list(decision.deciding_rule_identifiers),
                reason=decision.reason,
                layer_decisions=[
                    PolicyLayerDecision(
                        layer=layer_decision.layer,
                        verdict=layer_decision.verdict,
                        deciding_rules=list(layer_decision.deciding_rule_identifiers),
                        reason=layer_decision.reason,
                    )
                    for layer_decision in decision.layer_decisions
                ],
                message=f"Policy {decision.verdict} {policy_event.action_name} ({explanation})",
                procedure_id=self._procedure_identifier_for_events,
            )
        )

    def _emit_history_event(self, policy_event: PolicyEvent) -> None:
        if self._event_sink is None:
            return
        from tactus.protocols.models import PolicyHistoryEvent

        self._send_event(
            PolicyHistoryEvent(
                kind=policy_event.kind,
                action_group=policy_event.action_group,
                action_name=policy_event.action_name,
                agent_name=policy_event.agent_name,
                message=f"Policy history: {policy_event.action_name} {policy_event.kind}",
                procedure_id=self._procedure_identifier_for_events,
            )
        )

    def _send_event(self, policy_log_event: Any) -> None:
        try:
            self._event_sink(policy_log_event)
        except Exception:
            logger.debug("[POLICY] event sink raised", exc_info=True)


def requester_description_of(policy_event: PolicyEvent) -> str:
    if policy_event.agent_name:
        return f"agent {policy_event.agent_name}"
    return "procedure code"
