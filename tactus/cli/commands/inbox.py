"""CLI commands that show a reactive procedure's rules and test sample events against them."""

import json
from pathlib import Path
from typing import Optional

import typer

app = typer.Typer(help="Inspect a reactive procedure's inbox rules without running handlers")

JSON_OPTION_HELP = "Print machine-readable JSON instead of text"


def _loaded_rules_or_exit(procedure_file: Path):
    from tactus.reactive.rule_inspection import load_reactive_rules
    from tactus.validation.validator import TactusValidator, ValidationMode

    if not procedure_file.exists():
        typer.echo(f"Error: File not found: {procedure_file}", err=True)
        raise typer.Exit(1)
    validation = TactusValidator().validate(
        procedure_file.read_text(encoding="utf-8"), ValidationMode.FULL
    )
    for warning in validation.warnings:
        if "On.event" in warning.message:
            typer.echo(f"Warning: {warning.message}", err=True)
    if not validation.valid:
        for error in validation.errors:
            typer.echo(f"Error: {error.message}", err=True)
        raise typer.Exit(1)
    try:
        return load_reactive_rules(procedure_file)
    except Exception as load_error:
        typer.echo(f"Error: {load_error}", err=True)
        raise typer.Exit(1)


@app.command("show")
def show_rules(
    procedure_file: Path = typer.Argument(..., help="Path to a reactive procedure (.tac)"),
    as_json: bool = typer.Option(False, "--json", help=JSON_OPTION_HELP),
):
    """Print each On.event rule and its condition as a readable tree."""
    from tactus.reactive.rule_inspection import render_rules_lines, rules_as_data

    with _loaded_rules_or_exit(procedure_file) as loaded_rules:
        if as_json:
            typer.echo(json.dumps(rules_as_data(loaded_rules), indent=2))
        else:
            typer.echo("\n".join(render_rules_lines(loaded_rules)))


@app.command("test")
def test_event(
    procedure_file: Path = typer.Argument(..., help="Path to a reactive procedure (.tac)"),
    event: Path = typer.Option(..., "--event", help="JSON file holding one sample event"),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Accepted for clarity: this command never runs a handler"
    ),
    as_json: bool = typer.Option(False, "--json", help=JSON_OPTION_HELP),
):
    """Report which rules match a sample event, and which leaf conditions were true."""
    from tactus.reactive.rule_inspection import read_sample_event

    try:
        sample_event = read_sample_event(event)
    except (OSError, ValueError) as event_error:
        typer.echo(f"Error: cannot read the sample event: {event_error}", err=True)
        raise typer.Exit(1)
    with _loaded_rules_or_exit(procedure_file) as loaded_rules:
        evaluations = loaded_rules.evaluate_event(sample_event)
    if as_json:
        typer.echo(json.dumps([evaluation.to_dict() for evaluation in evaluations], indent=2))
        return
    for evaluation in evaluations:
        typer.echo("\n".join(evaluation.render_lines()))
    matched_names = [evaluation.rule_name for evaluation in evaluations if evaluation.matched]
    typer.echo(f"Matched rules: {', '.join(matched_names) if matched_names else 'none'}")


@app.command("dry-run", hidden=True)
def dry_run_alias(
    procedure_file: Path = typer.Argument(...),
    event: Path = typer.Option(..., "--event"),
    as_json: bool = typer.Option(False, "--json"),
):
    """Alias of 'inbox test'."""
    test_event(procedure_file, event, True, as_json)
