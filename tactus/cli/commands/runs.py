"""
`tactus runs` and `tactus resume`: the front door for runs that keep their place on disk.

Every `tactus run` is saved under .tac/storage as a trace with an id. `tactus runs` lists them,
and `tactus resume <id>` runs the same file with the same inputs again, replaying the steps the
run had already finished. See docs/RESUMING_RUNS.md for the replay rule.
"""

import json
from pathlib import Path
from typing import Any, Optional

import typer
from rich.console import Console
from rich.table import Table

from tactus.cli.run_identity import (
    STATUS_COMPLETED,
    STATUS_DISCARDED,
    command_line_arguments_for_inputs,
    command_line_arguments_for_run_options,
    default_run_storage_directory,
    hash_of_text,
    latest_run_of_procedure,
    resolve_run_id,
)

console = Console()

STATUS_STYLES = {
    "RUNNING": "yellow",
    "PAUSED": "blue",
    "COMPLETED": "green",
    "FAILED": "red",
    "DISCARDED": "dim",
}


def run_storage(storage_path: Optional[Path]) -> Any:
    from tactus.adapters.file_storage import FileStorage

    return FileStorage(str(storage_path or default_run_storage_directory()))


def list_saved_runs(
    storage_path: Optional[Path] = typer.Option(
        None, "--storage-path", help="Directory the runs were saved in (default: .tac/storage)"
    ),
    status: Optional[str] = typer.Option(
        None, "--status", help="Only runs with this status (RUNNING, PAUSED, COMPLETED, FAILED)"
    ),
    limit: int = typer.Option(20, "--limit", help="Most runs to list"),
    show_discarded: bool = typer.Option(
        False, "--all", help="Also list runs that were discarded by --fresh"
    ),
):
    """List saved runs, newest first, with the id to resume or trace each one."""
    saved_runs = run_storage(storage_path).list_runs()
    if not show_discarded:
        saved_runs = [run for run in saved_runs if run.status != STATUS_DISCARDED]
    if status:
        saved_runs = [run for run in saved_runs if run.status == status.upper()]
    saved_runs = saved_runs[:limit]
    if not saved_runs:
        console.print("[yellow]No saved runs found.[/yellow] Run a procedure with `tactus run`.")
        return
    table = Table(title="Runs")
    table.add_column("Run id", style="cyan", no_wrap=True)
    table.add_column("File", style="green")
    table.add_column("Status")
    table.add_column("Started")
    table.add_column("Inputs")
    table.add_column("Steps", justify="right")
    for run in saved_runs:
        style = STATUS_STYLES.get(run.status, "white")
        table.add_row(
            run.run_id,
            Path(run.file_path).name,
            f"[{style}]{run.status}[/{style}]"
            + (
                f"\nwaiting: {run.waiting_request.get('message')}"
                if run.status == "PAUSED" and run.waiting_request
                else ""
            ),
            run.start_time.strftime("%Y-%m-%d %H:%M"),
            json.dumps(run.inputs, default=str) if run.inputs else "-",
            str(len(run.execution_log)),
        )
    console.print(table)
    console.print(
        "[dim]Resume an unfinished run with `tactus resume <id>`; inspect one with "
        "`tactus trace-show <id>`.[/dim]"
    )


def parse_answer_for_request(request_type: str, answer_text: str) -> Any:
    """Turn the text given to --answer into the value the waiting Human request expects."""
    lowered = answer_text.strip().lower()
    if request_type == "approval":
        if lowered in {"yes", "y", "true", "1", "approve", "approved"}:
            return True
        if lowered in {"no", "n", "false", "0", "reject", "rejected", "deny"}:
            return False
        raise ValueError("an approval request is answered with yes or no")
    try:
        return json.loads(answer_text)
    except json.JSONDecodeError:
        return answer_text


def record_answer_for_waiting_request(
    storage_backend: Any, saved_run: Any, answer_text: str
) -> dict[str, Any]:
    """Store the answer so the resumed run finds it instead of asking again."""
    from tactus.adapters.control_loop import ControlLoopHandler
    from tactus.protocols.control import ControlResponse

    waiting_request = saved_run.waiting_request
    if saved_run.status == STATUS_COMPLETED or not waiting_request:
        raise ValueError(f"Run {saved_run.run_id} is not waiting on a Human request.")
    answer_value = parse_answer_for_request(str(waiting_request.get("request_type")), answer_text)
    response = ControlResponse(
        request_id=waiting_request["request_id"],
        value=answer_value,
        channel_id="resume",
        responder_id="tactus-resume",
    )
    procedure_id = saved_run.procedure_id or ""
    state = storage_backend.get_state(procedure_id) or {}
    key = f"{ControlLoopHandler.PENDING_KEY_PREFIX}{waiting_request['request_id']}"
    state[key] = {
        "request": dict(waiting_request),
        "response": response.model_dump(mode="json"),
        "responded_at": response.responded_at.isoformat(),
    }
    storage_backend.set_state(procedure_id, state)
    return waiting_request


def resume_saved_run(
    context: typer.Context,
    run_id: str = typer.Argument(..., help="Run id (or its unique beginning) from `tactus runs`"),
    storage_path: Optional[Path] = typer.Option(
        None, "--storage-path", help="Directory the runs were saved in (default: .tac/storage)"
    ),
    answer: Optional[str] = typer.Option(
        None,
        "--answer",
        help=(
            "Answer for the Human request the run is waiting on (yes/no for an approval, "
            "text or JSON otherwise); the run then continues without asking again."
        ),
    ),
):
    """Resume an unfinished run: same file, same inputs, finished steps replayed.

    The sandbox mode of the original run is reused; pass --sandbox or --no-sandbox to override it.
    Other options (--policy, --mcp-config ...) are passed on to `tactus run`.
    """
    storage_backend = run_storage(storage_path)
    try:
        saved_run = resolve_run_id(storage_backend, run_id)
    except (FileNotFoundError, ValueError) as lookup_error:
        console.print(f"[red]Error:[/red] {lookup_error} See `tactus runs`.")
        raise typer.Exit(1)

    if saved_run.status == STATUS_COMPLETED:
        console.print(
            f"Run {saved_run.run_id} already completed, so there is nothing to resume. "
            "Its result:"
        )
        console.print(f"  {saved_run.result}")
        console.print("[dim]Run the file again with `tactus run` for a new run.[/dim]")
        return
    if saved_run.status == STATUS_DISCARDED:
        console.print(
            f"[red]Error:[/red] Run {saved_run.run_id} was discarded by --fresh; its saved "
            "steps are gone."
        )
        raise typer.Exit(1)

    latest_run = latest_run_of_procedure(storage_backend, saved_run.procedure_id or "")
    if latest_run is not None and latest_run.run_id != saved_run.run_id:
        console.print(
            f"[red]Error:[/red] Run {saved_run.run_id} cannot be resumed: run "
            f"{latest_run.run_id} of the same file started after it and replaced its saved steps."
        )
        raise typer.Exit(1)

    if answer is not None:
        try:
            answered_request = record_answer_for_waiting_request(storage_backend, saved_run, answer)
        except ValueError as answer_error:
            console.print(f"[red]Error:[/red] {answer_error}")
            raise typer.Exit(1)
        console.print(f"Recorded the answer to: {answered_request['message']}")

    procedure_file = Path(saved_run.file_path)
    if not procedure_file.exists():
        console.print(f"[red]Error:[/red] The procedure file {procedure_file} no longer exists.")
        raise typer.Exit(1)
    if hash_of_text(procedure_file.read_text()) != saved_run.source_hash:
        console.print(
            f"[red]Error:[/red] {procedure_file} changed since run {saved_run.run_id} started, so "
            "its saved steps no longer match the code. Restore the file as it was, or run "
            "`tactus run --fresh` to start over."
        )
        raise typer.Exit(1)

    from typer.main import get_command

    from tactus.cli.app import app

    run_command = get_command(app).commands["run"]
    run_arguments = [str(procedure_file)]
    if saved_run.task_name:
        run_arguments.append(saved_run.task_name)
    run_arguments.extend(command_line_arguments_for_inputs(saved_run.inputs))
    if storage_path:
        run_arguments.extend(["--storage-path", str(storage_path)])
    run_arguments.extend(
        command_line_arguments_for_run_options(saved_run.run_options, context.args)
    )
    run_arguments.extend(context.args)
    exit_code = run_command.main(args=run_arguments, prog_name="tactus run", standalone_mode=False)
    raise typer.Exit(exit_code if isinstance(exit_code, int) else 0)


RESUME_CONTEXT_SETTINGS = {"allow_extra_args": True, "ignore_unknown_options": True}
