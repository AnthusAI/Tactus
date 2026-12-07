"""
The single policy decision point the broker consults before every privileged action.

The broker builds a PolicyRequest at each entry point and asks the decision
point to authorize it. The decision point adds history facts, asks the engine,
records a policy.decision event, and raises PolicyDeniedError on denial. After
the action finishes the broker reports its outcome so history-aware rules see
it. An engine that raises is treated as a denial, so a broken engine never
lets an action through.
"""

from __future__ import annotations

import dataclasses
import logging
from typing import Any, Callable, Optional

from tactus.policy.engine import PolicyDecision, PolicyDeniedError, PolicyEngine
from tactus.policy.history import (
    ACTION_OUTCOME_DENIED,
    ACTION_OUTCOME_FAILED,
    ACTION_OUTCOME_SUCCEEDED,
    NoPersistencePolicyHistoryStore,
    PolicyActionHistory,
)
from tactus.policy.policy_file import HistoryQueryDeclarations
from tactus.policy.vocabulary import PolicyRequest

logger = logging.getLogger(__name__)

ENGINE_ERROR_RULE_IDENTIFIER = "policy.engine-error"
ENGINE_ERROR_RULE_DESCRIPTION = (
    "The policy engine failed to reach a decision, so the action is denied"
)


class PolicyDecisionPoint:
    def __init__(
        self,
        policy_engine: PolicyEngine,
        *,
        event_handler: Optional[Callable[[dict[str, Any]], None]] = None,
        run_identifier: str = "",
        procedure_identifier: str = "",
        history_store: Any = None,
        history: Optional[PolicyActionHistory] = None,
    ):
        self._policy_engine = policy_engine
        self._event_handler = event_handler
        self._run_identifier = run_identifier
        self._procedure_identifier = procedure_identifier
        engine_history_queries = policy_engine.history_queries()
        self._history_queries = (
            engine_history_queries
            if isinstance(engine_history_queries, HistoryQueryDeclarations)
            else HistoryQueryDeclarations()
        )
        self._history_store = (
            history_store
            if history_store is not None and not self._history_queries.is_empty
            else NoPersistencePolicyHistoryStore()
        )
        if history is None and run_identifier:
            history = self._history_store.load(run_identifier)
        self._history = history or PolicyActionHistory()

    @property
    def policy_engine(self) -> PolicyEngine:
        return self._policy_engine

    @property
    def history(self) -> PolicyActionHistory:
        return self._history

    def _with_run_identity(self, policy_request: PolicyRequest) -> PolicyRequest:
        if policy_request.run_identifier:
            return policy_request
        return dataclasses.replace(
            policy_request,
            run_identifier=self._run_identifier,
            procedure_identifier=self._procedure_identifier or policy_request.procedure_identifier,
        )

    def _decide_failing_closed(self, policy_request: PolicyRequest) -> PolicyDecision:
        try:
            return self._policy_engine.decide(policy_request)
        except Exception:
            logger.exception("[POLICY] Engine %s raised; denying", self._policy_engine.engine_name)
            return PolicyDecision(
                permitted=False,
                rule_identifier=ENGINE_ERROR_RULE_IDENTIFIER,
                rule_description=ENGINE_ERROR_RULE_DESCRIPTION,
                engine_name=self._policy_engine.engine_name,
            )

    def _emit_decision_event(
        self,
        policy_request: PolicyRequest,
        policy_decision: PolicyDecision,
        broker_request_identifier: str,
    ) -> None:
        if self._event_handler is None:
            return
        from tactus.protocols.models import PolicyDecisionEvent

        decision_event = PolicyDecisionEvent(
            action=policy_request.action_kind.value,
            resource=policy_request.resource.to_event_payload(),
            decision=policy_decision.effect_name,
            rule_id=policy_decision.rule_identifier,
            rule_description=policy_decision.rule_description,
            engine=policy_decision.engine_name,
            run_id=policy_request.run_identifier or None,
            broker_request_id=broker_request_identifier or None,
            procedure_id=policy_request.procedure_identifier or None,
        )
        try:
            self._event_handler(decision_event.model_dump(mode="json"))
        except Exception:
            logger.debug("[POLICY] event_handler raised", exc_info=True)

    def authorize(
        self, policy_request: PolicyRequest, *, broker_request_identifier: str = ""
    ) -> PolicyDecision:
        policy_request = self._with_run_identity(policy_request)
        history_facts = self._history.compute_history_facts(self._history_queries)
        if history_facts:
            policy_request = policy_request.with_history_context(history_facts)
        policy_decision = self._decide_failing_closed(policy_request)
        log_level = logging.DEBUG if policy_decision.permitted else logging.WARNING
        logger.log(
            log_level,
            "[POLICY] %s %s on %s (rule %s)",
            policy_decision.effect_name,
            policy_request.action_kind.value,
            policy_request.resource.identifier,
            policy_decision.rule_identifier,
        )
        self._emit_decision_event(policy_request, policy_decision, broker_request_identifier)
        if not policy_decision.permitted:
            self._record(policy_request, broker_request_identifier, ACTION_OUTCOME_DENIED)
            raise PolicyDeniedError(policy_request, policy_decision)
        return policy_decision

    def record_action_outcome(
        self,
        policy_request: PolicyRequest,
        *,
        broker_request_identifier: str,
        succeeded: bool,
    ) -> None:
        self._record(
            policy_request,
            broker_request_identifier,
            ACTION_OUTCOME_SUCCEEDED if succeeded else ACTION_OUTCOME_FAILED,
        )

    def _record(
        self, policy_request: PolicyRequest, broker_request_identifier: str, outcome: str
    ) -> None:
        if not broker_request_identifier:
            return
        newly_recorded = self._history.record_action_outcome(
            broker_request_identifier=broker_request_identifier,
            action_kind=policy_request.action_kind,
            resource=policy_request.resource,
            outcome=outcome,
        )
        if newly_recorded and self._run_identifier:
            try:
                self._history_store.save(self._run_identifier, self._history)
            except Exception:
                logger.warning("[POLICY] Failed to persist policy history", exc_info=True)


def registered_host_tool_names_of(tool_registry: Any) -> Optional[frozenset[str]]:
    list_registered_tool_names = getattr(tool_registry, "registered_tool_names", None)
    return list_registered_tool_names() if callable(list_registered_tool_names) else None


def build_default_policy_decision_point(
    *,
    registered_host_tool_names=None,
    event_handler: Optional[Callable[[dict[str, Any]], None]] = None,
) -> PolicyDecisionPoint:
    from tactus.policy.builtin_allow_list_engine import BuiltinAllowListPolicyEngine

    return PolicyDecisionPoint(
        BuiltinAllowListPolicyEngine(registered_host_tool_names=registered_host_tool_names),
        event_handler=event_handler,
    )
