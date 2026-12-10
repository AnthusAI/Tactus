"""
Keeps a long-running procedure's Dogwood history bounded.

Verdicts only ever depend on events inside the longest temporal `within` window
across every policy layer. Events older than that window plus a safety margin
cannot change any future verdict, so they are dropped from each layer's
authorizer and from the durable journal. If any layer has a temporal operator
with no readable window, nothing is pruned and a warning says why.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from tactus.policy.temporal_window_analysis import combine_temporal_window_analyses

logger = logging.getLogger(__name__)

DEFAULT_SAFETY_MARGIN_SECONDS = 60.0
DEFAULT_PRUNE_INTERVAL_SECONDS = 300.0


@dataclass(frozen=True)
class PolicyHistoryPruningPlan:
    pruning_is_enabled: bool
    longest_window_seconds: float = 0.0
    reasons_pruning_is_disabled: tuple[str, ...] = ()

    def warning_text(self) -> Optional[str]:
        if self.pruning_is_enabled:
            return None
        return (
            "[POLICY] Policy history cannot be pruned, so it will grow for as long as this "
            "procedure runs: "
            + "; ".join(self.reasons_pruning_is_disabled)
            + ". Give every temporal condition a `within` window to let Tactus drop old history."
        )


@dataclass(frozen=True)
class PolicyHistoryPruningResult:
    pruned_event_count: int = 0
    compacted_record_count: int = 0


def pruning_plan_for(layered_decision_point: Any) -> PolicyHistoryPruningPlan:
    layer_analyses = []
    reasons: list[str] = []
    for layer, layer_decision_point in layered_decision_point.layer_decision_points:
        layer_analysis = getattr(layer_decision_point, "temporal_window_analysis", None)
        if layer_analysis is None:
            reasons.append(f"the {layer} layer does not report its temporal windows")
            layer_analyses.append(None)
            continue
        layer_analyses.append(layer_analysis)
        if not layer_analysis.is_bounded:
            reasons.append(
                f"the {layer} policy has an unbounded temporal rule "
                f"({', '.join(layer_analysis.unbounded_rule_descriptions)})"
            )
    combined_analysis = combine_temporal_window_analyses(layer_analyses)
    if reasons or combined_analysis is None:
        return PolicyHistoryPruningPlan(False, 0.0, tuple(reasons))
    return PolicyHistoryPruningPlan(True, combined_analysis.longest_window_seconds)


def warn_when_policy_history_cannot_be_pruned(
    pruning_plan: PolicyHistoryPruningPlan,
) -> None:
    warning_text = pruning_plan.warning_text()
    if warning_text is not None:
        logger.warning(warning_text)


def prune_policy_history(
    layered_decision_point: Any,
    now_whole_seconds: int,
    safety_margin_seconds: float = DEFAULT_SAFETY_MARGIN_SECONDS,
    pruning_plan: Optional[PolicyHistoryPruningPlan] = None,
) -> PolicyHistoryPruningResult:
    pruning_plan = pruning_plan or pruning_plan_for(layered_decision_point)
    if not pruning_plan.pruning_is_enabled:
        return PolicyHistoryPruningResult()
    oldest_timestamp_to_keep = int(
        now_whole_seconds - pruning_plan.longest_window_seconds - safety_margin_seconds
    )
    pruned_event_count = 0
    for _, layer_decision_point in layered_decision_point.layer_decision_points:
        pruned_event_count += layer_decision_point.prune_history_older_than(
            oldest_timestamp_to_keep
        )
    compacted_record_count = 0
    policy_history_journal = layered_decision_point.policy_history_journal
    if policy_history_journal is not None:
        compacted_record_count = policy_history_journal.compact_events_older_than(
            oldest_timestamp_to_keep
        )
    return PolicyHistoryPruningResult(pruned_event_count, compacted_record_count)


class PolicyHistoryPruner:
    """Prunes at a fixed interval on a background thread, or on demand with prune_now."""

    def __init__(
        self,
        layered_decision_point: Any,
        *,
        interval_seconds: float = DEFAULT_PRUNE_INTERVAL_SECONDS,
        safety_margin_seconds: float = DEFAULT_SAFETY_MARGIN_SECONDS,
        wall_clock: Callable[[], float] = time.time,
    ):
        self._layered_decision_point = layered_decision_point
        self._interval_seconds = interval_seconds
        self._safety_margin_seconds = safety_margin_seconds
        self._wall_clock = wall_clock
        self._stop_requested = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.pruning_plan = pruning_plan_for(layered_decision_point)
        self.total_pruned_event_count = 0

    def prune_now(self) -> PolicyHistoryPruningResult:
        pruning_result = prune_policy_history(
            self._layered_decision_point,
            int(self._wall_clock()),
            self._safety_margin_seconds,
            self.pruning_plan,
        )
        self.total_pruned_event_count += pruning_result.pruned_event_count
        if pruning_result.pruned_event_count or pruning_result.compacted_record_count:
            logger.info(
                "[POLICY] Pruned %d policy events and compacted %d stored records",
                pruning_result.pruned_event_count,
                pruning_result.compacted_record_count,
            )
        return pruning_result

    def start(self) -> None:
        warn_when_policy_history_cannot_be_pruned(self.pruning_plan)
        if not self.pruning_plan.pruning_is_enabled:
            return
        self._stop_requested.clear()
        self._thread = threading.Thread(
            target=self._prune_until_stopped, name="policy-history-pruner", daemon=True
        )
        self._thread.start()

    def stop(self, timeout_seconds: float = 5.0) -> None:
        self._stop_requested.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout_seconds)
            self._thread = None

    def _prune_until_stopped(self) -> None:
        while not self._stop_requested.wait(timeout=self._interval_seconds):
            try:
                self.prune_now()
            except Exception:
                logger.exception("[POLICY] Pruning the policy history failed")
