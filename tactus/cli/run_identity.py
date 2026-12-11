"""
Run identity for `tactus run`: every run gets an id, and the id decides what a rerun does.

The replay rule, in one place:

- A finished run (COMPLETED) is never replayed. Running the file again starts a new run with a new
  id, empty state and no saved steps, whatever the inputs are.
- A run that did not finish (paused for a human, a timer or child runs; failed; or interrupted)
  keeps its saved steps. Running the same file with the same task, inputs and source resumes it,
  and the steps it already finished are replayed instead of run again.
- A run that did not finish, rerun with different inputs or an edited source, is never resumed
  silently. A paused or interrupted run is refused loudly, because starting over would throw away
  the place it was waiting at. A failed run is replaced by a new run, because the usual reason to
  rerun it is that the file or the inputs were fixed.
- `--fresh` discards the unfinished run's saved steps and starts a new run.

Each run is saved as a trace (an ExecutionRun) in the run storage directory, so that
`tactus runs`, `tactus resume <id>` and the trace commands all find it.
"""

import hashlib
import json
import logging
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from tactus.protocols.models import ExecutionRun

logger = logging.getLogger(__name__)

DEFAULT_RUN_STORAGE_DIRECTORY = Path(".tac") / "storage"

STATUS_RUNNING = "RUNNING"
STATUS_PAUSED = "PAUSED"
STATUS_COMPLETED = "COMPLETED"
STATUS_FAILED = "FAILED"
STATUS_DISCARDED = "DISCARDED"

STATUSES_THAT_KEEP_SAVED_STEPS_TO_RESUME = frozenset({STATUS_RUNNING, STATUS_PAUSED, STATUS_FAILED})

STORAGE_STATUS_BY_CHECKPOINT_TYPE = {
    "external_children_wait": "WAITING_FOR_CHILDREN",
    "scheduled_continuation": "WAITING_FOR_TIME",
}
DEFAULT_PAUSED_STORAGE_STATUS = "WAITING_FOR_HUMAN"

DECISION_START_NEW = "start_new"
DECISION_RESUME = "resume"
DECISION_REFUSE = "refuse"


def default_run_storage_directory() -> Path:
    return Path.cwd() / DEFAULT_RUN_STORAGE_DIRECTORY


def hash_of_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def hash_of_task_and_inputs(task_name: Optional[str], inputs: Mapping[str, Any]) -> str:
    canonical_text = json.dumps(
        {"task": task_name or "", "inputs": dict(inputs)}, sort_keys=True, default=str
    )
    return hash_of_text(canonical_text)


def new_run_id(procedure_file: Path, now: Optional[datetime] = None) -> str:
    moment = now or datetime.now(timezone.utc)
    safe_stem = re.sub(r"[^A-Za-z0-9_.-]+", "-", Path(procedure_file).stem).strip("-") or "run"
    return f"{safe_stem}-{moment.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"


def json_safe(value: Any) -> Any:
    """A value that survives a trip through JSON, with anything else turned into text."""
    output = getattr(value, "output", None)
    if output is not None and not isinstance(value, (dict, list, str, int, float, bool)):
        value = output
    return json.loads(json.dumps(value, default=str))


def command_line_arguments_for_inputs(inputs: Mapping[str, Any]) -> list[str]:
    """`--param key=value` arguments that parse back to the same inputs."""
    arguments: list[str] = []
    for key, value in inputs.items():
        text = value if isinstance(value, str) else json.dumps(value)
        arguments.extend(["--param", f"{key}={text}"])
    return arguments


def storage_holds_runs(storage_backend: Any) -> bool:
    return all(
        callable(getattr(storage_backend, method_name, None))
        for method_name in ("save_run", "load_run", "list_runs")
    )


@dataclass
class RunDecision:
    kind: str
    run_id: str
    previous_run: Optional[ExecutionRun] = None
    notice: Optional[str] = None
    refusal: Optional[str] = None


def what_differs(previous_run: ExecutionRun, input_hash: str, source_hash: str) -> list[str]:
    differences = []
    if previous_run.input_hash != input_hash:
        differences.append("inputs")
    if previous_run.source_hash != source_hash:
        differences.append("source")
    return differences


def latest_run_of_procedure(storage_backend: Any, procedure_id: str) -> Optional[ExecutionRun]:
    if not storage_holds_runs(storage_backend):
        return None
    for saved_run in storage_backend.list_runs():
        if saved_run.procedure_id == procedure_id and saved_run.status != STATUS_DISCARDED:
            return saved_run
    return None


def decide_what_a_run_does(
    storage_backend: Any,
    procedure_file: Path,
    procedure_id: str,
    input_hash: str,
    source_hash: str,
    fresh: bool,
) -> RunDecision:
    """Apply the replay rule to the latest run saved for this procedure."""
    start_new = RunDecision(DECISION_START_NEW, new_run_id(procedure_file))
    previous_run = latest_run_of_procedure(storage_backend, procedure_id)
    if previous_run is None or previous_run.status not in STATUSES_THAT_KEEP_SAVED_STEPS_TO_RESUME:
        return start_new

    if fresh:
        start_new.previous_run = previous_run
        start_new.notice = (
            f"--fresh: discarded the saved steps of run {previous_run.run_id} "
            f"({previous_run.status})."
        )
        return start_new

    differences = what_differs(previous_run, input_hash, source_hash)
    if not differences:
        return RunDecision(
            DECISION_RESUME,
            previous_run.run_id,
            previous_run,
            notice=(
                f"Resuming run {previous_run.run_id} ({previous_run.status}): "
                "same inputs and source."
            ),
        )

    changed_text = " and ".join(differences)
    if previous_run.status == STATUS_FAILED:
        start_new.previous_run = previous_run
        start_new.notice = (
            f"Run {previous_run.run_id} failed and the {changed_text} changed since, so this is a "
            "new run. Its saved steps were discarded."
        )
        return start_new

    start_new.kind = DECISION_REFUSE
    start_new.previous_run = previous_run
    start_new.refusal = (
        f"Run {previous_run.run_id} of {Path(procedure_file).name} has not finished "
        f"({previous_run.status}), and the {changed_text} changed since it started.\n"
        "Starting a new run would throw away the place that run is waiting at. Choose one:\n"
        f"  tactus resume {previous_run.run_id}   resume it with its original inputs "
        "(needs the original source)\n"
        "  rerun this command with the original inputs and source to resume it\n"
        "  rerun this command with --fresh to discard that run and start a new one"
    )
    return start_new


def checkpoints_of_run(storage_backend: Any, procedure_id: str, run_id: str) -> list[Any]:
    procedure_metadata = storage_backend.load_procedure_metadata(procedure_id)
    return [entry for entry in procedure_metadata.execution_log if entry.run_id == run_id]


def forget_saved_steps_of_procedure(
    storage_backend: Any, procedure_id: str, keep_state: bool
) -> None:
    if not callable(getattr(storage_backend, "load_procedure_metadata", None)):
        return
    procedure_metadata = storage_backend.load_procedure_metadata(procedure_id)
    procedure_metadata.execution_log = []
    procedure_metadata.replay_index = 0
    procedure_metadata.status = STATUS_RUNNING
    procedure_metadata.waiting_on_message_id = None
    if not keep_state:
        procedure_metadata.state = {}
    storage_backend.save_procedure_metadata(procedure_id, procedure_metadata)


@dataclass
class CommandLineRun:
    """One `tactus run`: its id, what was decided, and the record kept for it."""

    storage_backend: Any
    procedure_file: Path
    procedure_id: str
    task_name: Optional[str]
    inputs: dict[str, Any]
    input_hash: str
    source_hash: str
    decision: RunDecision
    saves_runs: bool
    run_options: dict[str, Any] = field(default_factory=dict)
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    concluded: bool = False
    waiting_request: Optional[dict[str, Any]] = None

    @property
    def run_id(self) -> str:
        return self.decision.run_id

    @property
    def resumes_earlier_run(self) -> bool:
        return self.decision.kind == DECISION_RESUME

    def save_record(
        self,
        status: str,
        execution_log: Optional[list[Any]] = None,
        result: Any = None,
        error: Optional[str] = None,
        end_time: Optional[datetime] = None,
        waiting_request: Optional[dict[str, Any]] = None,
    ) -> None:
        if not self.saves_runs:
            return
        start_time = (
            self.decision.previous_run.start_time
            if self.resumes_earlier_run and self.decision.previous_run
            else self.started_at
        )
        self.storage_backend.save_run(
            ExecutionRun(
                run_id=self.run_id,
                procedure_name=self.procedure_file.stem,
                file_path=str(self.procedure_file),
                start_time=start_time,
                end_time=end_time,
                status=status,
                execution_log=execution_log or [],
                final_state={},
                procedure_id=self.procedure_id,
                task_name=self.task_name,
                inputs=json_safe(self.inputs),
                input_hash=self.input_hash,
                source_hash=self.source_hash,
                run_options=json_safe(self.run_options),
                result=json_safe(result),
                error=error,
                waiting_request=waiting_request,
            )
        )

    def discard_previous_run(self) -> None:
        previous_run = self.decision.previous_run
        if previous_run is None or not self.saves_runs:
            return
        previous_run.status = STATUS_DISCARDED
        previous_run.end_time = previous_run.end_time or datetime.now(timezone.utc)
        self.storage_backend.save_run(previous_run)

    def conclude(self, result: Any, failed_with_exception: bool) -> str:
        """Record how the run ended and return the status it ended with."""
        if self.concluded:
            return STATUS_FAILED
        self.concluded = True
        result_succeeded = isinstance(result, dict) and result.get("success") is True
        result_failed = (
            isinstance(result, dict)
            and result.get("success") is False
            and result.get("status") != "WAITING_FOR_HUMAN"
        )
        if failed_with_exception or result_failed:
            status = STATUS_FAILED
        elif result_succeeded and result.get("status") not in {
            "WAITING_FOR_TIME",
            "WAITING_FOR_CHILDREN",
        }:
            status = STATUS_COMPLETED
        else:
            status = STATUS_PAUSED

        execution_log: list[Any] = []
        storage_status = {
            STATUS_COMPLETED: STATUS_COMPLETED,
            STATUS_FAILED: STATUS_FAILED,
        }.get(status, DEFAULT_PAUSED_STORAGE_STATUS)
        try:
            execution_log = checkpoints_of_run(self.storage_backend, self.procedure_id, self.run_id)
            if status == STATUS_PAUSED and isinstance(result, dict) and result.get("status"):
                storage_status = str(result["status"])
            elif status == STATUS_PAUSED and execution_log:
                storage_status = STORAGE_STATUS_BY_CHECKPOINT_TYPE.get(
                    execution_log[-1].type, DEFAULT_PAUSED_STORAGE_STATUS
                )
            self.storage_backend.update_procedure_status(self.procedure_id, storage_status)
        except Exception as saving_error:
            logger.debug("Could not read back the steps of run %s: %s", self.run_id, saving_error)

        error_text = None
        if result_failed:
            error_text = str(result.get("error") or "the procedure failed")
        self.save_record(
            status,
            execution_log=execution_log,
            result=result.get("result") if result_succeeded else None,
            error=error_text,
            end_time=datetime.now(timezone.utc) if status != STATUS_PAUSED else None,
            waiting_request=self.waiting_request if status == STATUS_PAUSED else None,
        )
        return status

    def note_waiting_request(self, control_request: Any) -> None:
        self.waiting_request = {
            "request_id": control_request.request_id,
            "request_type": getattr(
                control_request.request_type, "value", control_request.request_type
            ),
            "message": control_request.message,
        }

    def closing_lines(self, status: str) -> list[str]:
        lines = [f"Run id: {self.run_id}"]
        if not self.saves_runs:
            lines.append(
                "This run used memory storage, so nothing was saved: it cannot be resumed and "
                "has no trace."
            )
            return lines
        if status == STATUS_PAUSED:
            lines.append(
                f"Paused. Resume it with: tactus resume {self.run_id}  "
                "(or run the same command again)."
            )
        elif status == STATUS_FAILED:
            lines.append(
                f"Failed. Run the same command again, or tactus resume {self.run_id}, to retry "
                "from the last step that finished."
            )
        lines.append(f"Trace: tactus trace-show {self.run_id}")
        return lines


def begin_command_line_run(
    storage_backend: Any,
    procedure_file: Path,
    procedure_id: str,
    task_name: Optional[str],
    inputs: Mapping[str, Any],
    source_text: str,
    fresh: bool,
    keeps_saved_steps_on_host: bool = True,
    run_options: Optional[Mapping[str, Any]] = None,
) -> CommandLineRun:
    """Decide what this run does and save its record; `decision.refusal` is set to stop it."""
    input_hash = hash_of_task_and_inputs(task_name, inputs)
    source_hash = hash_of_text(source_text)
    saves_runs = storage_holds_runs(storage_backend)
    if saves_runs:
        decision = decide_what_a_run_does(
            storage_backend, procedure_file, procedure_id, input_hash, source_hash, fresh
        )
    else:
        decision = RunDecision(DECISION_START_NEW, new_run_id(procedure_file))
    command_line_run = CommandLineRun(
        storage_backend=storage_backend,
        procedure_file=Path(procedure_file),
        procedure_id=procedure_id,
        task_name=task_name,
        inputs=dict(inputs),
        input_hash=input_hash,
        source_hash=source_hash,
        decision=decision,
        saves_runs=saves_runs,
        run_options=dict(run_options or {}),
    )
    if decision.kind == DECISION_REFUSE:
        return command_line_run

    if decision.previous_run is not None and decision.kind == DECISION_START_NEW:
        command_line_run.discard_previous_run()
    if decision.kind == DECISION_START_NEW and keeps_saved_steps_on_host:
        forget_saved_steps_of_procedure(storage_backend, procedure_id, keep_state=False)
    command_line_run.save_record(STATUS_RUNNING)
    return command_line_run


def resolve_run_id(storage_backend: Any, run_id_or_prefix: str) -> ExecutionRun:
    """The saved run with this id, or the only one whose id starts with it."""
    if not storage_holds_runs(storage_backend):
        raise FileNotFoundError("This storage does not keep runs.")
    saved_runs = storage_backend.list_runs()
    exact_matches = [run for run in saved_runs if run.run_id == run_id_or_prefix]
    if exact_matches:
        return exact_matches[0]
    prefix_matches = [run for run in saved_runs if run.run_id.startswith(run_id_or_prefix)]
    if len(prefix_matches) == 1:
        return prefix_matches[0]
    if prefix_matches:
        raise ValueError(
            f"{run_id_or_prefix!r} matches {len(prefix_matches)} runs: "
            + ", ".join(run.run_id for run in prefix_matches)
        )
    raise FileNotFoundError(f"No run {run_id_or_prefix!r} found.")


def command_line_arguments_for_run_options(
    run_options: Mapping[str, Any], explicit_arguments: Sequence[str]
) -> list[str]:
    """Flags that repeat the saved mode of a run, unless the caller already chose that mode."""
    chose_sandbox_mode = any(
        argument in {"--sandbox", "--no-sandbox"} for argument in explicit_arguments
    )
    if run_options.get("sandbox") is False and not chose_sandbox_mode:
        return ["--no-sandbox"]
    return []
