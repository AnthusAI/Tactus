"""
The Dogwood implementation of the Tactus policy decision point.

It holds one Dogwood authorizer per run, which keeps that run's event history
in memory. Any failure to reach a decision is a denial, so a broken policy
engine never lets an action through.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Optional, Sequence

from tactus.policy.decision_point import (
    PolicyConfigurationError,
    PolicyDecision,
    PolicyEvent,
    RecordedPolicyEvent,
)
from tactus.policy.policy_source_checks import describe_dogwood_diagnostic
from tactus.policy.vocabulary import (
    AUTHOR_POLICY_LAYER,
    POLICY_NAMESPACE,
    PRINCIPAL_ENTITY_TYPE,
    REQUEST_EVENT_KIND,
    RUN_ENTITY_TYPE,
    TOOL_ACTION_GROUP,
    PolicyToolDeclaration,
    ToolInputDoesNotMatchDeclaration,
    build_tool_action_schema,
    qualified_action_identifier,
    qualified_entity_type,
)

logger = logging.getLogger(__name__)

RULE_IDENTIFIER_ANNOTATION_PATTERN = re.compile(r'^@id\("((?:[^"\\]|\\.)*)"\)')
POLICY_ENGINE_FAILURE_REASON = "the policy engine could not reach a decision"


def whole_seconds_wall_clock() -> int:
    return int(time.time())


def rule_identifiers_in_source_order(
    policy_source: str,
    action_schema: str,
    rule_positions_as_written: Optional[Sequence[int]] = None,
) -> list[str]:
    import dogwood

    explained_rules = dogwood.explain(policy_source, action_schema)["informalization"]["rules"]
    rule_identifiers = []
    for rule_index, explained_rule in enumerate(explained_rules):
        identifier_match = RULE_IDENTIFIER_ANNOTATION_PATTERN.match(explained_rule["template"])
        if identifier_match:
            rule_identifiers.append(identifier_match.group(1))
            continue
        rule_position = rule_index + 1
        if rule_positions_as_written and rule_index < len(rule_positions_as_written):
            rule_position = rule_positions_as_written[rule_index]
        rule_identifiers.append(f"rule {rule_position}")
    return rule_identifiers


class DogwoodPolicyDecisionPoint:
    def __init__(
        self,
        policy_source: str,
        tool_declarations: Sequence[PolicyToolDeclaration],
        *,
        principal_identifier: str,
        run_identifier: str,
        procedure_name: str,
        call_depth: int = 0,
        layer: str = AUTHOR_POLICY_LAYER,
        source_label: str = "",
        event_sink: Optional[Callable[[Any], None]] = None,
        procedure_identifier_for_events: Optional[str] = None,
        whole_seconds_clock: Callable[[], int] = whole_seconds_wall_clock,
        rule_positions_as_written: Optional[Sequence[int]] = None,
    ):
        import dogwood

        self._dogwood = dogwood
        self._policy_source = policy_source
        self._tool_declarations_by_name = {
            tool_declaration.name: tool_declaration for tool_declaration in tool_declarations
        }
        self._action_schema = build_tool_action_schema(list(tool_declarations))
        self._principal_identifier = principal_identifier
        self._run_identifier = run_identifier
        self._procedure_name = procedure_name
        self._call_depth = call_depth
        self._layer = layer
        self._event_sink = event_sink
        self._procedure_identifier_for_events = procedure_identifier_for_events
        self._whole_seconds_clock = whole_seconds_clock
        self._last_timestamp = 0

        try:
            validation_report = dogwood.validate(policy_source, self._action_schema)
        except dogwood.DogwoodError as validation_failure:
            raise PolicyConfigurationError(
                [describe_dogwood_diagnostic(validation_failure.diagnostic, policy_source)],
                source_label=source_label,
            ) from validation_failure
        if not validation_report["passed"]:
            raise PolicyConfigurationError(
                [
                    describe_dogwood_diagnostic(validation_error, policy_source)
                    for validation_error in validation_report["errors"]
                ],
                source_label=source_label,
            )
        self._rule_identifiers = rule_identifiers_in_source_order(
            policy_source, self._action_schema, rule_positions_as_written
        )
        self._authorizer = dogwood.DogwoodAuthorizer(policy_source, self._action_schema)

    @property
    def action_schema(self) -> str:
        return self._action_schema

    @property
    def rule_identifiers(self) -> list[str]:
        return list(self._rule_identifiers)

    def governs_action(self, action_group: str, action_name: str) -> bool:
        return action_group == TOOL_ACTION_GROUP and action_name in self._tool_declarations_by_name

    def _next_timestamp(self) -> int:
        self._last_timestamp = max(self._whole_seconds_clock(), self._last_timestamp)
        return self._last_timestamp

    def _dogwood_event_for(self, policy_event: PolicyEvent, timestamp: int) -> dict[str, Any]:
        tool_declaration = self._tool_declarations_by_name[policy_event.action_name]
        policy_input_record = tool_declaration.policy_input_record_for(
            dict(policy_event.input_arguments or {})
        )
        request_time_text = (
            datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat().replace("+00:00", "Z")
        )
        event_context: dict[str, Any] = {
            "tactus": {
                "agent": policy_event.agent_name,
                "procedure": self._procedure_name,
                "depth": self._call_depth,
            },
            "system": {"now": {"__extn": {"fn": "datetime", "arg": request_time_text}}},
        }
        dogwood_event: dict[str, Any] = {
            "kind": policy_event.kind,
            "action": qualified_action_identifier(policy_event.action_name),
            "timestamp": timestamp,
            "principal": {
                "type": qualified_entity_type(PRINCIPAL_ENTITY_TYPE),
                "id": self._principal_identifier,
            },
            "resource": {
                "type": qualified_entity_type(RUN_ENTITY_TYPE),
                "id": self._run_identifier,
            },
            "context": event_context,
        }
        if policy_input_record is not None:
            event_context["input"] = policy_input_record
            dogwood_event["logged"] = {"input": policy_input_record}
        return dogwood_event

    def _decision_from_authorizer_result(
        self, action_name: str, authorizer_result: Optional[Mapping[str, Any]]
    ) -> PolicyDecision:
        if authorizer_result is None:
            return self._failed_closed_decision(action_name, POLICY_ENGINE_FAILURE_REASON)
        deciding_rule_identifiers = tuple(
            (
                self._rule_identifiers[rule_position]
                if 0 <= rule_position < len(self._rule_identifiers)
                else f"rule {rule_position + 1}"
            )
            for rule_position in authorizer_result.get("determining_rules", [])
        )
        if authorizer_result.get("errors"):
            logger.warning(
                "[POLICY] Dogwood reported errors deciding %s: %s",
                action_name,
                authorizer_result["errors"],
            )
        if authorizer_result.get("allowed"):
            return PolicyDecision(
                allowed=True,
                action_name=action_name,
                layer=self._layer,
                deciding_rule_identifiers=deciding_rule_identifiers,
            )
        if deciding_rule_identifiers:
            reason = ""
        elif authorizer_result.get("errors"):
            reason = POLICY_ENGINE_FAILURE_REASON
        else:
            reason = f'no rule permits {POLICY_NAMESPACE}::Action::"{action_name}"'
        return PolicyDecision(
            allowed=False,
            action_name=action_name,
            layer=self._layer,
            deciding_rule_identifiers=deciding_rule_identifiers,
            reason=reason,
        )

    def _failed_closed_decision(self, action_name: str, reason: str) -> PolicyDecision:
        return PolicyDecision(
            allowed=False, action_name=action_name, layer=self._layer, reason=reason
        )

    def request(self, policy_event: PolicyEvent) -> PolicyDecision:
        try:
            dogwood_event = self._dogwood_event_for(policy_event, self._next_timestamp())
        except ToolInputDoesNotMatchDeclaration as input_mismatch:
            decision = self._failed_closed_decision(policy_event.action_name, str(input_mismatch))
        else:
            try:
                authorizer_result = self._authorizer.is_authorized(dogwood_event)
            except Exception:
                logger.exception("[POLICY] Dogwood raised deciding %s", policy_event.action_name)
                authorizer_result = None
            decision = self._decision_from_authorizer_result(
                policy_event.action_name, authorizer_result
            )
        self._emit_decision_event(policy_event, decision)
        return decision

    def record_outcome(self, policy_event: PolicyEvent) -> None:
        try:
            self._authorizer.is_authorized(
                self._dogwood_event_for(policy_event, self._next_timestamp())
            )
        except Exception:
            logger.warning(
                "[POLICY] Could not add %s %s to policy history",
                policy_event.action_name,
                policy_event.kind,
                exc_info=True,
            )
            return
        self._emit_history_event(policy_event)

    def restore(self, recorded_events: Sequence[RecordedPolicyEvent]) -> list[str]:
        self._authorizer.reset()
        self._last_timestamp = 0
        verdict_mismatches = []
        for recorded_event in recorded_events:
            self._last_timestamp = max(self._last_timestamp, recorded_event.timestamp)
            try:
                authorizer_result = self._authorizer.is_authorized(
                    self._dogwood_event_for(recorded_event.event, self._last_timestamp)
                )
            except Exception as restore_error:
                verdict_mismatches.append(
                    f"{recorded_event.event.action_name} {recorded_event.event.kind} "
                    f"could not be restored: {restore_error}"
                )
                continue
            if (
                recorded_event.event.kind != REQUEST_EVENT_KIND
                or recorded_event.recorded_verdict is None
            ):
                continue
            restored_verdict = self._decision_from_authorizer_result(
                recorded_event.event.action_name, authorizer_result
            ).verdict
            if restored_verdict != recorded_event.recorded_verdict:
                verdict_mismatches.append(
                    f"{recorded_event.event.action_name} was recorded as "
                    f"{recorded_event.recorded_verdict} but the policy now says {restored_verdict}"
                )
        return verdict_mismatches

    def _emit_decision_event(self, policy_event: PolicyEvent, decision: PolicyDecision) -> None:
        log_level = logging.DEBUG if decision.allowed else logging.INFO
        logger.log(
            log_level,
            "[POLICY] %s %s by %s (%s: %s)",
            decision.verdict,
            policy_event.action_name,
            policy_event.agent_name,
            decision.layer,
            decision.explanation,
        )
        if self._event_sink is None:
            return
        from tactus.protocols.models import PolicyDecisionEvent

        self._send_event(
            PolicyDecisionEvent(
                layer=decision.layer,
                action_group=policy_event.action_group,
                action_name=policy_event.action_name,
                agent_name=policy_event.agent_name,
                verdict=decision.verdict,
                deciding_rules=list(decision.deciding_rule_identifiers),
                reason=decision.reason,
                message=(
                    f"Policy {decision.verdict} {policy_event.action_name} "
                    f"({decision.layer}: {decision.explanation})"
                ),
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
