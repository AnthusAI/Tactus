"""
Rendering of `tactus validate` results for a terminal.

Prints each finding as `file:line:column`, the offending source line with a
caret, and a summary of what the file declares when it is valid.
"""

from pathlib import Path
from typing import Optional

from rich.console import Console
from rich.markup import escape
from rich.table import Table


def _declared_names(mapping_or_none) -> list:
    if not mapping_or_none:
        return []
    return sorted(str(name) for name in mapping_or_none)


def declaration_summary_rows(registry) -> list:
    if registry is None:
        return []
    named_procedures = getattr(registry, "named_procedures", None) or {}
    rows = [
        ("Procedures", _declared_names(named_procedures)),
        ("Agents", _declared_names(getattr(registry, "agents", None))),
        ("Tools", _declared_names(getattr(registry, "lua_tools", None))),
        ("Toolsets", _declared_names(getattr(registry, "toolsets", None))),
        ("Decisions", _declared_names(getattr(registry, "decisions", None))),
        ("Inputs", _declared_names(getattr(registry, "input_schema", None))),
        ("Outputs", _declared_names(getattr(registry, "output_schema", None))),
    ]
    return [(label, names) for label, names in rows if names]


def _print_finding(console: Console, file_label: str, source_lines: list, finding) -> None:
    level = getattr(finding, "level", "warning")
    color = "red" if level == "error" else "yellow"
    location_text = file_label
    line_number: Optional[int] = None
    column_number = 0
    finding_location = getattr(finding, "location", None)
    if finding_location:
        line_number, column_number = finding_location
        location_text = f"{file_label}:{line_number}:{column_number + 1}"
    console.print(
        f"[{color}]{escape(location_text)}: {level}: {escape(finding.message)}[/{color}]",
        soft_wrap=True,
    )
    if line_number is not None and 1 <= line_number <= len(source_lines):
        source_line = source_lines[line_number - 1].rstrip()
        gutter = f"{line_number:>5} | "
        console.print(f"[dim]{gutter}[/dim]{escape(source_line)}", highlight=False, soft_wrap=True)
        console.print(
            f"[dim]{' ' * (len(gutter) - 2)}| [/dim]{' ' * column_number}[{color}]^[/{color}]",
            highlight=False,
            soft_wrap=True,
        )


def render_validation_report(
    console: Console,
    workflow_file: Path,
    source_content: str,
    result,
    quick: bool,
) -> int:
    """Print the report and return the process exit code (0 valid, 1 invalid)."""
    source_lines = source_content.splitlines()
    file_label = workflow_file.name
    for warning in result.warnings:
        _print_finding(console, file_label, source_lines, warning)
    if not result.valid:
        for error in result.errors:
            _print_finding(console, file_label, source_lines, error)
        error_count = len(result.errors)
        noun = "error" if error_count == 1 else "errors"
        console.print(f"\n[red]✗ {file_label} is not valid: {error_count} {noun}[/red]")
        return 1

    warning_count = len(result.warnings)
    suffix = ""
    if warning_count:
        suffix = f" with {warning_count} warning{'s' if warning_count != 1 else ''}"
    if quick:
        console.print(
            f"[green]✓ {file_label}: syntax is valid{suffix}[/green] "
            "[dim](quick mode checks syntax only)[/dim]"
        )
        return 0

    console.print(f"[green]✓ {file_label} is valid{suffix}[/green]")
    rows = declaration_summary_rows(result.registry)
    if rows:
        table = Table(title="Declared in this file")
        table.add_column("Kind", style="cyan")
        table.add_column("Names", style="magenta")
        for label, names in rows:
            table.add_row(label, ", ".join(names))
        console.print(table)
    return 0
