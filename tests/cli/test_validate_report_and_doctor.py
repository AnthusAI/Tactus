import io
from pathlib import Path

from rich.console import Console

from tactus.cli.doctor import (
    STATUS_OK,
    STATUS_WARNING,
    check_provider_keys,
    check_storage,
    render_checks,
    run_all_checks,
)
from tactus.cli.validate_report import render_validation_report
from tactus.validation import TactusValidator, ValidationMode


def render(source: str, quick: bool = False):
    buffer = io.StringIO()
    console = Console(file=buffer, width=200, force_terminal=False)
    mode = ValidationMode.QUICK if quick else ValidationMode.FULL
    result = TactusValidator().validate(source, mode)
    exit_code = render_validation_report(console, Path("sample.tac"), source, result, quick)
    return exit_code, buffer.getvalue()


def test_invalid_report_shows_location_source_line_and_caret():
    exit_code, output = render("Proceduer {\n  function(input) return {} end\n}\n")
    assert exit_code == 1
    assert "sample.tac:1:1: error: Unknown block 'Proceduer'" in output
    assert "1 | Proceduer {" in output
    assert "^" in output
    assert "is not valid: 1 error" in output


def test_valid_report_has_no_placeholder_values():
    exit_code, output = render(
        "Procedure {\n  output = { ok = field.boolean{required = true} },\n"
        "  function(input) return {ok = true} end\n}\n"
    )
    assert exit_code == 0
    assert "is valid" in output
    assert "N/A" not in output
    assert "YAML" not in output
    assert "ok" in output


def test_quick_report_says_it_only_checked_syntax():
    exit_code, output = render("Proceduer { }", quick=True)
    assert exit_code == 0
    assert "syntax is valid" in output


def test_provider_keys_report_names_never_values():
    checks = check_provider_keys({"OPENAI_API_KEY": "sk-secret-value"})
    assert checks[0].status == STATUS_OK
    assert "OPENAI_API_KEY" in checks[0].detail
    assert "sk-secret-value" not in checks[0].detail


def test_missing_provider_keys_is_a_warning_with_remedy():
    checks = check_provider_keys({})
    assert checks[0].status == STATUS_WARNING
    assert checks[0].remedy


def test_storage_check_reports_default_directory(tmp_path):
    (tmp_path / ".tac" / "storage").mkdir(parents=True)
    checks = check_storage(tmp_path)
    assert str(tmp_path / ".tac" / "storage") in checks[0].detail


def test_doctor_renders_every_section_and_returns_zero_without_problems():
    buffer = io.StringIO()
    console = Console(file=buffer, width=200, force_terminal=False)
    exit_code = render_checks(console, run_all_checks())
    output = buffer.getvalue()
    for section in ("Install", "Extras", "Docker", "Keys", "Storage"):
        assert section in output
    assert exit_code == 0
