"""Loads a reactive procedure's rules and evaluates sample events without running any handler."""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from tactus.reactive.rule_conditions import (
    CONDITION_KIND_ALWAYS,
    CONDITION_KIND_FUNCTION,
    CONDITION_KIND_MATCHER,
)
from tactus.reactive.rule_matchers import MatchExplanation


@dataclass
class RuleEvaluation:
    """The outcome of one rule for one sample event."""

    rule_name: str
    rule_source: str
    condition_kind: str
    source_applies: bool
    matched: bool
    explanation: Optional[MatchExplanation] = None

    def render_lines(self) -> list[str]:
        if not self.source_applies:
            return [f"{self.rule_name}: no match (listens to source '{self.rule_source}')"]
        verdict = "MATCH" if self.matched else "no match"
        rendered_lines = [f"{self.rule_name}: {verdict}"]
        if self.explanation is not None:
            rendered_lines.extend(f"  {line}" for line in self.explanation.render_lines())
        elif self.condition_kind == CONDITION_KIND_FUNCTION:
            rendered_lines.append("  custom function condition (only true or false is known)")
        else:
            rendered_lines.append("  no condition: every event from the source matches")
        return rendered_lines

    def to_dict(self) -> dict[str, Any]:
        evaluation_data: dict[str, Any] = {
            "rule": self.rule_name,
            "source": self.rule_source,
            "condition_kind": self.condition_kind,
            "source_applies": self.source_applies,
            "matched": self.matched,
        }
        if self.explanation is not None:
            evaluation_data["explanation"] = self.explanation.to_dict()
        return evaluation_data


class LoadedReactiveRules:
    """A reactive procedure loaded far enough to hold its rules, with no event ever handled."""

    def __init__(self, running_procedure: Any):
        self.running_procedure = running_procedure
        self.session_state = running_procedure.session_state

    @property
    def rules(self) -> list[Any]:
        return self.session_state.event_rules

    def find_rule(self, rule_name: str) -> Any:
        for rule in self.rules:
            if rule.name == rule_name:
                return rule
        known_names = ", ".join(rule.name for rule in self.rules) or "none"
        raise KeyError(f"No On.event rule named '{rule_name}' (rules: {known_names})")

    def evaluate_rule(self, rule: Any, event: dict[str, Any]) -> RuleEvaluation:
        source_applies = rule.source == event.get("source")
        if not source_applies:
            return RuleEvaluation(rule.name, rule.source, rule.condition_kind, False, False, None)
        if rule.condition_kind == CONDITION_KIND_ALWAYS or rule.when is None:
            return RuleEvaluation(rule.name, rule.source, CONDITION_KIND_ALWAYS, True, True, None)
        if rule.condition_kind == CONDITION_KIND_MATCHER:
            explanation = rule.matcher.explain(event)
            return RuleEvaluation(
                rule.name, rule.source, rule.condition_kind, True, explanation.matched, explanation
            )
        lua_event = self.session_state.convert_event_for_lua(event)
        return RuleEvaluation(
            rule.name, rule.source, rule.condition_kind, True, bool(rule.when(lua_event)), None
        )

    def evaluate_event(self, event: dict[str, Any]) -> list[RuleEvaluation]:
        return [self.evaluate_rule(rule, event) for rule in self.rules]

    def close(self) -> None:
        self.running_procedure.stop(timeout_seconds=5.0)

    def __enter__(self) -> "LoadedReactiveRules":
        return self

    def __exit__(self, *exception_details: Any) -> None:
        self.close()


def load_reactive_rules(source_path: Path) -> LoadedReactiveRules:
    from tactus.reactive.running_procedure import RunningReactiveProcedure

    resolved_path = Path(source_path).resolve()
    running_procedure = RunningReactiveProcedure(
        source=resolved_path.read_text(encoding="utf-8"),
        procedure_id=f"inspect_{resolved_path.stem}",
        source_file_path=str(resolved_path),
    ).start()
    return LoadedReactiveRules(running_procedure)


def render_rules_lines(loaded_rules: LoadedReactiveRules) -> list[str]:
    rendered_lines: list[str] = []
    for rule in loaded_rules.rules:
        rendered_lines.append(f'On.event "{rule.name}" (source: {rule.source})')
        if rule.condition_kind == CONDITION_KIND_MATCHER:
            rendered_lines.extend(f"  {line}" for line in rule.matcher.describe_lines())
        elif rule.condition_kind == CONDITION_KIND_FUNCTION:
            rendered_lines.append("  custom function (uninspectable)")
        else:
            rendered_lines.append("  matches every event from the source")
    return rendered_lines


def rules_as_data(loaded_rules: LoadedReactiveRules) -> list[dict[str, Any]]:
    return [
        {
            "rule": rule.name,
            "source": rule.source,
            "condition_kind": rule.condition_kind,
            "matcher": rule.matcher.to_dict() if rule.matcher is not None else None,
        }
        for rule in loaded_rules.rules
    ]


def read_sample_event(event_json_path: Path) -> dict[str, Any]:
    parsed_event = json.loads(Path(event_json_path).read_text(encoding="utf-8"))
    if not isinstance(parsed_event, dict):
        raise ValueError("A sample event file must contain one JSON object")
    return parsed_event
