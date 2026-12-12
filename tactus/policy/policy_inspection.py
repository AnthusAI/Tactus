"""
The work behind the `tactus policy` commands.

A procedure is loaded the way a run loads it, so its tool list includes
required modules, toolsets and MCP servers, and the runtime stops right after
installing the policy, before any agent turn. The commands then read the
installed layers: their rules, the action schema, Dogwood's explanation, and
a recorded run's history replayed through Dogwood's own replay.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from tactus.adapters.storage_identifiers import identifier_from_file_stem
from tactus.policy.decision_point import RecordedPolicyEvent
from tactus.policy.dogwood_trace_format import dogwood_trace_line
from tactus.policy.durable_policy_history import (
    POLICY_EVENT_RECORD_TYPE,
    recorded_policy_event_from_record,
)
from tactus.policy.vocabulary import REQUEST_EVENT_KIND, build_tool_action_schema

POLICY_LOG_PREFIX = "[POLICY] "


@dataclass
class InspectedProcedurePolicy:
    procedure_file: Path
    layer_decision_points: list[tuple[str, Any]] = field(default_factory=list)
    policy_sources_as_written_by_layer: dict[str, str] = field(default_factory=dict)
    source_labels_by_layer: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    error: Optional[str] = None

    @property
    def has_policy(self) -> bool:
        return bool(self.layer_decision_points)

    def union_action_schema(self) -> str:
        declarations_by_name = {}
        for _, layer_decision_point in self.layer_decision_points:
            for tool_declaration in layer_decision_point.tool_declarations:
                declarations_by_name.setdefault(tool_declaration.name, tool_declaration)
        return build_tool_action_schema(list(declarations_by_name.values()))


class PolicyWarningCollector(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.WARNING)
        self.collected_warnings: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        if message.startswith(POLICY_LOG_PREFIX):
            self.collected_warnings.append(message[len(POLICY_LOG_PREFIX) :])


def default_procedure_identifier_for(procedure_file: Path) -> str:
    return f"cli-{identifier_from_file_stem(Path(procedure_file).stem)}"


async def inspect_procedure_policy(
    procedure_file: Path,
    *,
    operator_policy_file: Optional[Path] = None,
    mcp_servers: Optional[Mapping[str, Any]] = None,
    tool_paths: Optional[Sequence[str]] = None,
    procedure_identifier: Optional[str] = None,
) -> InspectedProcedurePolicy:
    from tactus.adapters.memory import MemoryStorage
    from tactus.core.mocking import MockManager, set_current_mock_manager
    from tactus.core.runtime import TactusRuntime

    procedure_file = Path(procedure_file)
    inspected_policy = InspectedProcedurePolicy(procedure_file=procedure_file)
    runtime = TactusRuntime(
        procedure_id=procedure_identifier or default_procedure_identifier_for(procedure_file),
        storage_backend=MemoryStorage(),
        source_file_path=str(procedure_file),
        mcp_servers=dict(mcp_servers or {}),
        tool_paths=list(tool_paths or []),
        operator_policy_file=operator_policy_file,
    )
    runtime.stop_after_installing_policy = True
    runtime.mock_manager = MockManager()
    set_current_mock_manager(runtime.mock_manager)
    runtime.mock_all_agents = True
    warning_collector = PolicyWarningCollector()
    policy_logger = logging.getLogger("tactus.policy")
    policy_logger.addHandler(warning_collector)
    runtime_logger = logging.getLogger("tactus.core.runtime")
    previous_runtime_logger_level = runtime_logger.level
    runtime_logger.setLevel(logging.CRITICAL)
    previous_mock_mode = os.environ.get("TACTUS_MOCK_MODE")
    os.environ["TACTUS_MOCK_MODE"] = "1"
    try:
        execution_result = await runtime.execute(procedure_file.read_text(), format="lua")
    finally:
        policy_logger.removeHandler(warning_collector)
        runtime_logger.setLevel(previous_runtime_logger_level)
        if previous_mock_mode is None:
            os.environ.pop("TACTUS_MOCK_MODE", None)
        else:
            os.environ["TACTUS_MOCK_MODE"] = previous_mock_mode
    inspected_policy.warnings = warning_collector.collected_warnings
    if not execution_result.get("success"):
        error_text = str(execution_result.get("error") or "the procedure did not load")
        inspected_policy.error = error_text.removeprefix("Unexpected error: ")
        return inspected_policy
    layered_decision_point = runtime.policy_decision_point
    if layered_decision_point is not None:
        inspected_policy.layer_decision_points = list(layered_decision_point.layer_decision_points)
    for policy_layer_source in runtime.policy_layer_sources:
        inspected_policy.policy_sources_as_written_by_layer[policy_layer_source.layer] = (
            policy_layer_source.policy_source
        )
        inspected_policy.source_labels_by_layer[policy_layer_source.layer] = (
            policy_layer_source.source_label
        )
    return inspected_policy


def count_of_rules_as_written(policy_source: str) -> int:
    import dogwood

    return len(dogwood.explain(policy_source)["informalization"]["rules"])


def validation_report_lines(inspected_policy: InspectedProcedurePolicy) -> list[str]:
    report_lines = []
    for layer, _ in inspected_policy.layer_decision_points:
        policy_source = inspected_policy.policy_sources_as_written_by_layer.get(layer, "")
        rule_count = count_of_rules_as_written(policy_source)
        report_lines.append(
            f"{layer} policy ({inspected_policy.source_labels_by_layer.get(layer, '')}): "
            f"OK, {rule_count} rule{'' if rule_count == 1 else 's'}"
        )
    return report_lines


def explanation_text(inspected_policy: InspectedProcedurePolicy) -> str:
    import dogwood

    explained_layers = []
    for layer, layer_decision_point in inspected_policy.layer_decision_points:
        policy_source = inspected_policy.policy_sources_as_written_by_layer.get(
            layer, layer_decision_point.policy_source
        )
        explained_text = dogwood.explain(policy_source, layer_decision_point.action_schema)[
            "text"
        ].strip()
        if len(inspected_policy.layer_decision_points) > 1:
            explained_text = (
                f"{layer} policy ({inspected_policy.source_labels_by_layer.get(layer, '')}):\n\n"
                + explained_text
            )
        explained_layers.append(explained_text)
    return "\n\n".join(explained_layers)


@dataclass(frozen=True)
class ChangedPolicyDecision:
    layer: str
    recorded_event: RecordedPolicyEvent
    recorded_verdict: str
    replayed_verdict: str
    replayed_deciding_rules: tuple[str, ...]

    def description(self) -> str:
        event = self.recorded_event.event
        agent_text = f" (agent {event.agent_name})" if event.agent_name else ""
        recorded_time_text = datetime.fromtimestamp(
            self.recorded_event.timestamp, tz=timezone.utc
        ).strftime("%Y-%m-%d %H:%M:%S UTC")
        deciding_rules_text = ", ".join(self.replayed_deciding_rules) or (
            "no rule permits it" if self.replayed_verdict == "deny" else "no rule"
        )
        return (
            f"{event.action_name}{agent_text} at {recorded_time_text}: was "
            f"{self.recorded_verdict}, now {self.replayed_verdict} "
            f"({self.layer}: {deciding_rules_text})"
        )


@dataclass
class PolicyReplayReport:
    procedure_identifier: str
    replayed_event_count: int
    changed_decisions: list[ChangedPolicyDecision] = field(default_factory=list)
    rejected_trace_lines: list[str] = field(default_factory=list)


def recorded_events_of_latest_run(
    storage_backend: Any, procedure_identifier: str
) -> list[RecordedPolicyEvent]:
    policy_event_records = [
        record
        for record in storage_backend.load_policy_events(procedure_identifier)
        if isinstance(record, Mapping) and record.get("record_type") == POLICY_EVENT_RECORD_TYPE
    ]
    if not policy_event_records:
        return []
    latest_run_identifier = policy_event_records[-1].get("run_id")
    return [
        recorded_policy_event_from_record(record)
        for record in policy_event_records
        if record.get("run_id") == latest_run_identifier
    ]


def top_level_layer_decision_points(
    inspected_policy: InspectedProcedurePolicy,
) -> list[tuple[str, Any]]:
    return [
        (layer, layer_decision_point)
        for layer, layer_decision_point in inspected_policy.layer_decision_points
        if layer in inspected_policy.policy_sources_as_written_by_layer
    ]


def recorded_events_every_layer_knows(
    inspected_policy: InspectedProcedurePolicy, recorded_events: Sequence[RecordedPolicyEvent]
) -> list[RecordedPolicyEvent]:
    layer_decision_points = top_level_layer_decision_points(inspected_policy)
    return [
        recorded_event
        for recorded_event in recorded_events
        if all(
            layer_decision_point.governs_action(
                recorded_event.event.action_group, recorded_event.event.action_name
            )
            for _, layer_decision_point in layer_decision_points
        )
    ]


def dogwood_trace_for(
    layer_decision_point: Any, recorded_events: Sequence[RecordedPolicyEvent]
) -> str:
    return "\n".join(
        dogwood_trace_line(
            layer_decision_point.dogwood_event_for(recorded_event.event, recorded_event.timestamp)
        )
        for recorded_event in recorded_events
    )


def replay_recorded_events(
    inspected_policy: InspectedProcedurePolicy,
    recorded_events: Sequence[RecordedPolicyEvent],
    procedure_identifier: str,
) -> PolicyReplayReport:
    import dogwood

    replayable_events = recorded_events_every_layer_knows(inspected_policy, recorded_events)
    replay_report = PolicyReplayReport(
        procedure_identifier=procedure_identifier, replayed_event_count=len(replayable_events)
    )
    union_action_schema = inspected_policy.union_action_schema()
    request_events = [
        recorded_event
        for recorded_event in replayable_events
        if recorded_event.event.kind == REQUEST_EVENT_KIND
    ]
    for layer, layer_decision_point in top_level_layer_decision_points(inspected_policy):
        replay_result = dogwood.replay(
            layer_decision_point.policy_source,
            union_action_schema,
            dogwood_trace_for(layer_decision_point, replayable_events),
        )
        replay_report.rejected_trace_lines.extend(
            str(rejected_line) for rejected_line in replay_result.get("rejected") or []
        )
        rule_identifiers = layer_decision_point.rule_identifiers
        for replayed_verdict in replay_result.get("verdicts", []):
            request_index = replayed_verdict["index"]
            if request_index >= len(request_events):
                continue
            request_event = request_events[request_index]
            recorded_verdict = request_event.recorded_verdicts_by_layer.get(layer)
            if recorded_verdict is None or recorded_verdict == replayed_verdict["verdict"]:
                continue
            replay_report.changed_decisions.append(
                ChangedPolicyDecision(
                    layer=layer,
                    recorded_event=request_event,
                    recorded_verdict=recorded_verdict,
                    replayed_verdict=replayed_verdict["verdict"],
                    replayed_deciding_rules=tuple(
                        (
                            rule_identifiers[rule_position]
                            if 0 <= rule_position < len(rule_identifiers)
                            else f"rule {rule_position + 1}"
                        )
                        for rule_position in replayed_verdict.get("determining_rules", [])
                    ),
                )
            )
    return replay_report


def replay_report_lines(replay_report: PolicyReplayReport) -> list[str]:
    report_lines = [
        f"Replayed {replay_report.replayed_event_count} events from run "
        f"{replay_report.procedure_identifier} against the current policy."
    ]
    changed_decisions = replay_report.changed_decisions
    if not changed_decisions:
        report_lines.append("No decision would change.")
    else:
        report_lines.append(
            f"{len(changed_decisions)} decision{'' if len(changed_decisions) == 1 else 's'} "
            "would change:"
        )
        report_lines.extend(
            f"  {changed_decision.description()}" for changed_decision in changed_decisions
        )
    for rejected_trace_line in replay_report.rejected_trace_lines:
        report_lines.append(f"Dogwood could not read a recorded event: {rejected_trace_line}")
    return report_lines


@dataclass
class ExportedPolicyBundle:
    directory: Path
    written_file_names: list[str]
    request_count: int
    layers_whose_replay_differs: list[str]


def export_policy_bundle(
    inspected_policy: InspectedProcedurePolicy,
    recorded_events: Sequence[RecordedPolicyEvent],
    export_directory: Path,
) -> ExportedPolicyBundle:
    import dogwood

    export_directory = Path(export_directory)
    export_directory.mkdir(parents=True, exist_ok=True)
    layer_decision_points = top_level_layer_decision_points(inspected_policy)
    replayable_events = recorded_events_every_layer_knows(inspected_policy, recorded_events)
    request_events = [
        recorded_event
        for recorded_event in replayable_events
        if recorded_event.event.kind == REQUEST_EVENT_KIND
    ]
    union_action_schema = inspected_policy.union_action_schema()
    trace_text = (
        dogwood_trace_for(layer_decision_points[0][1], replayable_events)
        if layer_decision_points
        else ""
    )
    written_file_names = []

    def write_bundle_file(file_name: str, file_text: str) -> None:
        (export_directory / file_name).write_text(file_text)
        written_file_names.append(file_name)

    layers_whose_replay_differs = []
    for layer, layer_decision_point in layer_decision_points:
        write_bundle_file(f"{layer}.dw", layer_decision_point.policy_source)
        expected_verdicts = [
            request_event.recorded_verdicts_by_layer.get(layer, "none")
            for request_event in request_events
        ]
        write_bundle_file(
            f"expected-{layer}.txt",
            "".join(f"{expected_verdict}\n" for expected_verdict in expected_verdicts),
        )
        replayed_verdicts = [
            replayed_verdict["verdict"]
            for replayed_verdict in dogwood.replay(
                layer_decision_point.policy_source, union_action_schema, trace_text
            ).get("verdicts", [])
        ]
        if replayed_verdicts != expected_verdicts:
            layers_whose_replay_differs.append(layer)
    write_bundle_file("schema.cedarschema", union_action_schema)
    write_bundle_file("trace.log", trace_text + ("\n" if trace_text else ""))
    return ExportedPolicyBundle(
        directory=export_directory,
        written_file_names=written_file_names,
        request_count=len(request_events),
        layers_whose_replay_differs=layers_whose_replay_differs,
    )
