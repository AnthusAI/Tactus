"""
CLI commands that check, explain, replay and export a procedure's Dogwood policy.
"""

import asyncio
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console

app = typer.Typer(help="Check, explain, replay and export a procedure's Dogwood policy")
console = Console()

OPERATOR_POLICY_OPTION_HELP = (
    "Operator Dogwood policy file. Defaults to operator_policy in user or system configuration."
)
DEFAULT_RUN_STORAGE_DIRECTORY = Path(".tac") / "storage"


def inspected_policy_or_exit(procedure_file: Path, operator_policy_file: Optional[Path]):
    from tactus.core.config_manager import ConfigManager
    from tactus.policy.operator_policy_sources import operator_policy_file_for_command_line_run
    from tactus.policy.policy_inspection import inspect_procedure_policy

    if not procedure_file.exists():
        console.print(f"[red]Error:[/red] File not found: {procedure_file}")
        raise typer.Exit(1)
    from tactus.core.procedure_config_trust import emit_ignored_procedure_settings_warning

    merged_configuration = ConfigManager().load_cascade(procedure_file)
    emit_ignored_procedure_settings_warning()
    inspected_policy = asyncio.run(
        inspect_procedure_policy(
            procedure_file,
            operator_policy_file=operator_policy_file_for_command_line_run(
                procedure_file, operator_policy_file
            ),
            mcp_servers=merged_configuration.get("mcp_servers") or {},
            tool_paths=merged_configuration.get("tool_paths") or [],
        )
    )
    if inspected_policy.error is not None:
        console.print(inspected_policy.error, markup=False, highlight=False)
        raise typer.Exit(1)
    return inspected_policy


def exit_when_there_is_no_policy(inspected_policy) -> None:
    if inspected_policy.has_policy:
        return
    console.print(
        f"{inspected_policy.procedure_file} has no Policy block and no operator policy applies.",
        markup=False,
        highlight=False,
    )
    raise typer.Exit(0)


def print_plain(text: str) -> None:
    console.print(text, markup=False, highlight=False, soft_wrap=True)


@app.command("validate")
def validate_policy(
    procedure_file: Path = typer.Argument(..., help="Procedure file (.tac)"),
    policy: Optional[Path] = typer.Option(None, "--policy", help=OPERATOR_POLICY_OPTION_HELP),
):
    """Check a procedure's policy against its full tool list without running it."""
    from tactus.policy.policy_inspection import validation_report_lines

    inspected_policy = inspected_policy_or_exit(procedure_file, policy)
    exit_when_there_is_no_policy(inspected_policy)
    for report_line in validation_report_lines(inspected_policy):
        print_plain(report_line)
    for policy_warning in inspected_policy.warnings:
        print_plain(policy_warning)


@app.command("schema")
def show_policy_schema(
    procedure_file: Path = typer.Argument(..., help="Procedure file (.tac)"),
    policy: Optional[Path] = typer.Option(None, "--policy", help=OPERATOR_POLICY_OPTION_HELP),
):
    """Print the Dogwood action schema Tactus builds for a procedure."""
    inspected_policy = inspected_policy_or_exit(procedure_file, policy)
    exit_when_there_is_no_policy(inspected_policy)
    print_plain(inspected_policy.union_action_schema())


@app.command("explain")
def explain_policy(
    procedure_file: Path = typer.Argument(..., help="Procedure file (.tac)"),
    policy: Optional[Path] = typer.Option(None, "--policy", help=OPERATOR_POLICY_OPTION_HELP),
):
    """Read a procedure's policy back in plain English, using Dogwood's explainer."""
    from tactus.policy.policy_inspection import explanation_text

    inspected_policy = inspected_policy_or_exit(procedure_file, policy)
    exit_when_there_is_no_policy(inspected_policy)
    print_plain(explanation_text(inspected_policy))


def recorded_events_or_exit(procedure_file: Path, run: Optional[str], storage: Optional[Path]):
    from tactus.adapters.file_storage import FileStorage
    from tactus.policy.policy_inspection import (
        default_procedure_identifier_for,
        recorded_events_of_latest_run,
    )

    procedure_identifier = run or default_procedure_identifier_for(procedure_file)
    storage_directory = storage or DEFAULT_RUN_STORAGE_DIRECTORY
    recorded_events = recorded_events_of_latest_run(
        FileStorage(storage_dir=str(storage_directory)), procedure_identifier
    )
    if not recorded_events:
        console.print(
            f"No policy history for run {procedure_identifier} in {storage_directory}. "
            "Policy history is saved by runs that use file storage "
            "(tactus run --storage file).",
            markup=False,
            highlight=False,
        )
        raise typer.Exit(1)
    return procedure_identifier, recorded_events


@app.command("replay")
def replay_policy(
    procedure_file: Path = typer.Argument(..., help="Procedure file (.tac)"),
    policy: Optional[Path] = typer.Option(None, "--policy", help=OPERATOR_POLICY_OPTION_HELP),
    run: Optional[str] = typer.Option(
        None, "--run", help="Run to replay. Defaults to the last tactus run of this file."
    ),
    storage: Optional[Path] = typer.Option(
        None, "--storage", help="Directory the run was stored in. Defaults to .tac/storage."
    ),
):
    """Replay a recorded run's policy history against the policy as it is now."""
    from tactus.policy.policy_inspection import replay_recorded_events, replay_report_lines

    inspected_policy = inspected_policy_or_exit(procedure_file, policy)
    exit_when_there_is_no_policy(inspected_policy)
    procedure_identifier, recorded_events = recorded_events_or_exit(procedure_file, run, storage)
    for report_line in replay_report_lines(
        replay_recorded_events(inspected_policy, recorded_events, procedure_identifier)
    ):
        print_plain(report_line)


@app.command("export")
def export_policy(
    procedure_file: Path = typer.Argument(..., help="Procedure file (.tac)"),
    to: Path = typer.Option(..., "--to", help="Directory to write the Dogwood bundle to"),
    policy: Optional[Path] = typer.Option(None, "--policy", help=OPERATOR_POLICY_OPTION_HELP),
    run: Optional[str] = typer.Option(
        None, "--run", help="Run to export. Defaults to the last tactus run of this file."
    ),
    storage: Optional[Path] = typer.Option(
        None, "--storage", help="Directory the run was stored in. Defaults to .tac/storage."
    ),
):
    """Export a recorded run as a plain Dogwood bundle: policies, schema and trace."""
    from tactus.policy.policy_inspection import export_policy_bundle

    inspected_policy = inspected_policy_or_exit(procedure_file, policy)
    exit_when_there_is_no_policy(inspected_policy)
    procedure_identifier, recorded_events = recorded_events_or_exit(procedure_file, run, storage)
    exported_bundle = export_policy_bundle(inspected_policy, recorded_events, to)
    print_plain(
        f"Exported run {procedure_identifier} ({exported_bundle.request_count} requests) to "
        f"{exported_bundle.directory}: {', '.join(exported_bundle.written_file_names)}"
    )
    for differing_layer in exported_bundle.layers_whose_replay_differs:
        print_plain(
            f"Dogwood replays the {differing_layer} policy to different verdicts from the ones "
            "recorded, because the policy changed after the run."
        )
