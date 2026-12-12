"""
`tactus doctor`: a read-only report on whether this machine is ready to run Tactus.

Every check returns a DoctorCheck. Nothing is modified and key values are never
printed, only the names of the variables that are set.
"""

import importlib.util
import os
import platform
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

PROVIDER_KEY_VARIABLES = (
    ("OpenAI", "OPENAI_API_KEY"),
    ("Anthropic", "ANTHROPIC_API_KEY"),
    ("Google", "GOOGLE_API_KEY"),
    ("Gemini", "GEMINI_API_KEY"),
    ("Azure OpenAI", "AZURE_OPENAI_API_KEY"),
    ("AWS (Bedrock)", "AWS_ACCESS_KEY_ID"),
    ("AWS profile", "AWS_PROFILE"),
)

OPTIONAL_EXTRA_MODULES = (
    ("aws", "boto3", "AWS Bedrock and S3 support"),
    ("agentcore", "bedrock_agentcore", "AgentCore deployment"),
    ("cli", "typer", "command line interface"),
    ("cli", "behave", "BDD tests (tactus test)"),
    ("docs", "markdown", "documentation rendering"),
)

DEFAULT_STORAGE_RELATIVE_PATH = Path(".tac") / "storage"

STATUS_OK = "ok"
STATUS_WARNING = "warning"
STATUS_PROBLEM = "problem"


@dataclass
class DoctorCheck:
    section: str
    name: str
    status: str
    detail: str
    remedy: Optional[str] = None


def check_installation() -> list:
    import tactus

    checks = [
        DoctorCheck(
            "Install",
            "Tactus version",
            STATUS_OK,
            f"{getattr(tactus, '__version__', 'unknown')} at {Path(tactus.__file__).parent}",
        )
    ]
    python_version = ".".join(str(part) for part in sys.version_info[:3])
    checks.append(
        DoctorCheck(
            "Install",
            "Python",
            STATUS_OK,
            f"{python_version} ({platform.system()} {platform.machine()})",
        )
    )
    return checks


def check_optional_extras() -> list:
    checks = []
    for extra_name, module_name, purpose in OPTIONAL_EXTRA_MODULES:
        present = importlib.util.find_spec(module_name) is not None
        checks.append(
            DoctorCheck(
                "Extras",
                f"{module_name} ({purpose})",
                STATUS_OK if present else STATUS_WARNING,
                "installed" if present else "not installed",
                None if present else f'pip install "tactus[{extra_name}]"',
            )
        )
    return checks


def check_docker() -> list:
    from tactus.sandbox.docker_manager import DockerManager, is_docker_available

    available, reason = is_docker_available()
    if not available:
        return [
            DoctorCheck(
                "Docker",
                "Docker daemon",
                STATUS_WARNING,
                reason,
                "Start Docker, or run procedures with --no-sandbox",
            )
        ]
    checks = [DoctorCheck("Docker", "Docker daemon", STATUS_OK, "running")]
    manager = DockerManager()
    image_present = manager.image_exists()
    checks.append(
        DoctorCheck(
            "Docker",
            f"Sandbox image {manager.full_image_name}",
            STATUS_OK if image_present else STATUS_WARNING,
            "present" if image_present else "not built yet",
            (
                None
                if image_present
                else "tactus sandbox rebuild (or it builds on first sandboxed run)"
            ),
        )
    )
    return checks


def check_provider_keys(environment: Optional[dict] = None) -> list:
    environment = os.environ if environment is None else environment
    found = [
        f"{provider} ({variable_name})"
        for provider, variable_name in PROVIDER_KEY_VARIABLES
        if environment.get(variable_name)
    ]
    if found:
        return [DoctorCheck("Keys", "Provider credentials", STATUS_OK, "found " + ", ".join(found))]
    return [
        DoctorCheck(
            "Keys",
            "Provider credentials",
            STATUS_WARNING,
            "no provider key variables are set",
            "export OPENAI_API_KEY=... (or another provider key), or put it in a .env file "
            "next to your procedure; procedures without agents do not need one",
        )
    ]


def check_storage(working_directory: Optional[Path] = None) -> list:
    working_directory = Path.cwd() if working_directory is None else working_directory
    storage_directory = working_directory / DEFAULT_STORAGE_RELATIVE_PATH
    if storage_directory.is_dir():
        entry_count = sum(1 for _ in storage_directory.iterdir())
        detail = f"{storage_directory} ({entry_count} entries)"
    else:
        detail = f"{storage_directory} (not created yet; made on first run)"
    checks = [DoctorCheck("Storage", "Run storage in this directory", STATUS_OK, detail)]
    config_path = working_directory / ".tactus" / "config.yml"
    checks.append(
        DoctorCheck(
            "Storage",
            "Project config",
            STATUS_OK,
            str(config_path) if config_path.is_file() else f"none at {config_path}",
        )
    )
    return checks


def run_all_checks() -> list:
    checks: list = []
    for check_function in (
        check_installation,
        check_optional_extras,
        check_docker,
        check_provider_keys,
        check_storage,
    ):
        try:
            checks.extend(check_function())
        except Exception as unexpected_error:
            checks.append(
                DoctorCheck(
                    check_function.__name__.replace("check_", "").title(),
                    "check failed to run",
                    STATUS_PROBLEM,
                    str(unexpected_error),
                )
            )
    return checks


def render_checks(console, checks: list) -> int:
    """Print the checks grouped by section; return 1 only when a check is a problem."""
    from rich.markup import escape

    symbols = {STATUS_OK: "[green]✓[/green]", STATUS_WARNING: "[yellow]![/yellow]"}
    symbols[STATUS_PROBLEM] = "[red]✗[/red]"
    current_section = None
    for check in checks:
        if check.section != current_section:
            current_section = check.section
            console.print(f"\n[bold]{current_section}[/bold]")
        console.print(
            f"  {symbols[check.status]} {escape(check.name)}: {escape(check.detail)}",
            soft_wrap=True,
        )
        if check.remedy:
            console.print(f"      [dim]{escape(check.remedy)}[/dim]", soft_wrap=True)
    problem_count = sum(1 for check in checks if check.status == STATUS_PROBLEM)
    warning_count = sum(1 for check in checks if check.status == STATUS_WARNING)
    console.print(f"\n{problem_count} problem(s), {warning_count} warning(s)")
    return 1 if problem_count else 0
