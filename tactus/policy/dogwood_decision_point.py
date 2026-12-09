"""
The Dogwood implementation of the Tactus policy decision point.

It holds one Dogwood authorizer per run, which keeps that run's event history
in memory. Any failure to reach a decision is a denial, so a broken policy
engine never lets an action through.
"""

from __future__ import annotations

import dataclasses
import logging
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Optional, Sequence

from tactus.policy.decision_point import (
    PolicyConfigurationError,
    PolicyDecision,
    PolicyEvent,
    RecordedPolicyEvent,
)
from tactus.policy.lowered_policy_rules import LoweredPolicyRule, lowered_policy_rules
from tactus.policy.policy_source_checks import describe_dogwood_diagnostic
from tactus.policy.temporal_window_analysis import (
    TemporalWindowAnalysis,
    analyze_temporal_windows,
)
from tactus.policy.vocabulary import (
    AUTHOR_POLICY_LAYER,
    POLICY_NAMESPACE,
    PRINCIPAL_ENTITY_TYPE,
    REQUEST_EVENT_KIND,
    RESPONSE_EVENT_KIND,
    RUN_ENTITY_TYPE,
    PolicyToolDeclaration,
    ToolInputDoesNotMatchDeclaration,
    build_tool_action_schema,
    built_in_action_declarations,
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


def declarations_by_name_with_built_in_actions(
    tool_declarations: Sequence[PolicyToolDeclaration],
) -> dict[str, PolicyToolDeclaration]:
    declarations_by_name = {
        declaration.name: declaration for declaration in built_in_action_declarations()
    }
    for tool_declaration in tool_declarations:
        declarations_by_name[tool_declaration.name] = tool_declaration
    return declarations_by_name


@dataclass(frozen=True)
class PolicyFittedToActions:
    policy_source: str
    additional_action_declarations: Sequence[PolicyToolDeclaration] = ()
    rule_positions_as_written: Optional[Sequence[int]] = None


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
        refit_policy_to_actions: Optional[
            Callable[[Sequence[PolicyToolDeclaration]], PolicyFittedToActions]
        ] = None,
        additional_action_declarations: Sequence[PolicyToolDeclaration] = (),
    ):
        import dogwood

        self._dogwood = dogwood
        self._lock = threading.RLock()
        self._source_label = source_label
        self._recorded_events: list[RecordedPolicyEvent] = []
        self._principal_identifier = principal_identifier
        self._run_identifier = run_identifier
        self._procedure_name = procedure_name
        self._call_depth = call_depth
        self._layer = layer
        self._event_sink = event_sink
        self._procedure_identifier_for_events = procedure_identifier_for_events
        self._whole_seconds_clock = whole_seconds_clock
        self._last_timestamp = 0
        self._refit_policy_to_actions = refit_policy_to_actions
        self._procedure_action_declarations = list(tool_declarations)
        self._compile(
            PolicyFittedToActions(
                policy_source, tuple(additional_action_declarations), rule_positions_as_written
            )
        )

    def _compile(self, fitted_policy: PolicyFittedToActions) -> None:
        dogwood = self._dogwood
        policy_source = fitted_policy.policy_source
        tool_declarations_by_name = declarations_by_name_with_built_in_actions(
            [
                *fitted_policy.additional_action_declarations,
                *self._procedure_action_declarations,
            ]
        )
        action_schema = build_tool_action_schema(list(tool_declarations_by_name.values()))
        try:
            validation_report = dogwood.validate(policy_source, action_schema)
        except dogwood.DogwoodError as validation_failure:
            raise PolicyConfigurationError(
                [describe_dogwood_diagnostic(validation_failure.diagnostic, policy_source)],
                source_label=self._source_label,
            ) from validation_failure
        if not validation_report["passed"]:
            raise PolicyConfigurationError(
                [
                    describe_dogwood_diagnostic(validation_error, policy_source)
                    for validation_error in validation_report["errors"]
                ],
                source_label=self._source_label,
            )
        self._policy_source = policy_source
        self._tool_declarations_by_name = tool_declarations_by_name
        self._action_schema = action_schema
        self._rule_identifiers = rule_identifiers_in_source_order(
            policy_source, action_schema, fitted_policy.rule_positions_as_written
        )
        self._lowered_rules = lowered_policy_rules(
            dogwood.lower(policy_source, action_schema)["cedar_policies"]
        )
        self._authorizer = dogwood.DogwoodAuthorizer(policy_source, action_schema)
        self._temporal_window_analysis = analyze_temporal_windows(policy_source)

    @property
    def temporal_window_analysis(self) -> TemporalWindowAnalysis:
        return self._temporal_window_analysis

    @property
    def last_timestamp(self) -> int:
        with self._lock:
            return self._last_timestamp

    def prune_history_older_than(self, oldest_timestamp_to_keep: int) -> int:
        """Drop recorded events older than the timestamp and rebuild the authorizer from the rest.

        The caller is responsible for choosing a timestamp no later than now minus the longest
        temporal window, which keeps every future verdict identical to the full history's.
        """
        with self._lock:
            events_to_keep = [
                dataclasses.replace(
                    recorded_event, recorded_verdict=None, recorded_verdicts_by_layer={}
                )
                for recorded_event in self._recorded_events
                if recorded_event.timestamp >= oldest_timestamp_to_keep
            ]
            pruned_count = len(self._recorded_events) - len(events_to_keep)
            if pruned_count == 0:
                return 0
            latest_timestamp_before_pruning = self._last_timestamp
            self._restore_holding_lock(events_to_keep)
            self._last_timestamp = max(self._last_timestamp, latest_timestamp_before_pruning)
            return pruned_count

    @property
    def layer(self) -> str:
        return self._layer

    @property
    def action_schema(self) -> str:
        return self._action_schema

    @property
    def policy_source(self) -> str:
        return self._policy_source

    @property
    def source_label(self) -> str:
        return self._source_label

    def dogwood_event_for(self, policy_event: PolicyEvent, timestamp: int) -> dict[str, Any]:
        return self._dogwood_event_for(policy_event, timestamp)

    @property
    def rule_identifiers(self) -> list[str]:
        return list(self._rule_identifiers)

    @property
    def lowered_rules(self) -> list[LoweredPolicyRule]:
        return list(self._lowered_rules)

    @property
    def recorded_events(self) -> list[RecordedPolicyEvent]:
        with self._lock:
            return list(self._recorded_events)

    @property
    def tool_declarations(self) -> list[PolicyToolDeclaration]:
        return list(self._tool_declarations_by_name.values())

    @property
    def procedure_action_declarations(self) -> list[PolicyToolDeclaration]:
        return list(self._procedure_action_declarations)

    def governs_action(self, action_group: str, action_name: str) -> bool:
        return action_name in self._tool_declarations_by_name

    def action_groups_of(self, action_name: str) -> tuple[str, ...]:
        return self._tool_declarations_by_name[action_name].action_groups

    def extend_with_actions(self, additional_declarations: Sequence[PolicyToolDeclaration]) -> None:
        with self._lock:
            known_procedure_action_names = {
                declaration.name for declaration in self._procedure_action_declarations
            }
            new_declarations = [
                declaration
                for declaration in additional_declarations
                if declaration.name not in known_procedure_action_names
            ]
            if not new_declarations:
                return
            self._procedure_action_declarations.extend(new_declarations)
            if self._refit_policy_to_actions is not None:
                fitted_policy = self._refit_policy_to_actions(self._procedure_action_declarations)
            else:
                fitted_policy = PolicyFittedToActions(self._policy_source)
            self._compile(fitted_policy)
            recorded_events = list(self._recorded_events)
            self._restore_holding_lock(recorded_events)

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
                "procedure": (
                    policy_event.procedure_name
                    if policy_event.procedure_name is not None
                    else self._procedure_name
                ),
                "depth": (
                    policy_event.call_depth
                    if policy_event.call_depth is not None
                    else self._call_depth
                ),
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
        logged_values: dict[str, Any] = {}
        if policy_input_record is not None:
            event_context["input"] = policy_input_record
            logged_values["input"] = policy_input_record
        if policy_event.kind == RESPONSE_EVENT_KIND:
            policy_output_record = tool_declaration.policy_output_record_for(
                dict(policy_event.output_values or {})
            )
            if policy_output_record is not None:
                logged_values["output"] = policy_output_record
        if logged_values:
            dogwood_event["logged"] = logged_values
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
        deciding_rule_descriptions = tuple(
            (
                self._lowered_rules[rule_position].description
                if 0 <= rule_position < len(self._lowered_rules)
                else ""
            )
            for rule_position in authorizer_result.get("determining_rules", [])
        )
        if authorizer_result.get("allowed"):
            return PolicyDecision(
                allowed=True,
                action_name=action_name,
                layer=self._layer,
                deciding_rule_identifiers=deciding_rule_identifiers,
                deciding_rule_descriptions=deciding_rule_descriptions,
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
            deciding_rule_descriptions=deciding_rule_descriptions,
            reason=reason,
        )

    def _failed_closed_decision(self, action_name: str, reason: str) -> PolicyDecision:
        return PolicyDecision(
            allowed=False, action_name=action_name, layer=self._layer, reason=reason
        )

    def request(self, policy_event: PolicyEvent) -> PolicyDecision:
        with self._lock:
            return self._request_holding_lock(policy_event)

    def _request_holding_lock(self, policy_event: PolicyEvent) -> PolicyDecision:
        if policy_event.action_name not in self._tool_declarations_by_name:
            decision = self._failed_closed_decision(
                policy_event.action_name,
                f'{POLICY_NAMESPACE}::Action::"{policy_event.action_name}" '
                "is not an action this policy knows",
            )
            self._emit_decision_event(policy_event, decision)
            return decision
        timestamp = self._next_timestamp()
        try:
            dogwood_event = self._dogwood_event_for(policy_event, timestamp)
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
            if authorizer_result is not None:
                self._recorded_events.append(
                    RecordedPolicyEvent(policy_event, timestamp, decision.verdict)
                )
        self._emit_decision_event(policy_event, decision)
        return decision

    def record_outcome(self, policy_event: PolicyEvent) -> None:
        with self._lock:
            self._record_outcome_holding_lock(policy_event)

    def _record_outcome_holding_lock(self, policy_event: PolicyEvent) -> None:
        if policy_event.action_name not in self._tool_declarations_by_name:
            return
        timestamp = self._next_timestamp()
        try:
            self._authorizer.is_authorized(self._dogwood_event_for(policy_event, timestamp))
        except Exception:
            logger.warning(
                "[POLICY] Could not add %s %s to policy history",
                policy_event.action_name,
                policy_event.kind,
                exc_info=True,
            )
            return
        self._recorded_events.append(RecordedPolicyEvent(policy_event, timestamp))
        self._emit_history_event(policy_event)

    def restore(self, recorded_events: Sequence[RecordedPolicyEvent]) -> list[str]:
        with self._lock:
            return self._restore_holding_lock(recorded_events)

    def _restore_holding_lock(self, recorded_events: Sequence[RecordedPolicyEvent]) -> list[str]:
        self._authorizer.reset()
        self._last_timestamp = 0
        self._recorded_events = []
        verdict_mismatches = []
        for recorded_event in recorded_events:
            if recorded_event.event.action_name not in self._tool_declarations_by_name:
                continue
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
            self._recorded_events.append(recorded_event)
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
        logger.debug(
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
