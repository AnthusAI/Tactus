import json

from typer.testing import CliRunner

from tactus.cli.app import app
from tactus.core.resume_binding import default_procedure_id_for_file

TWO_APPROVALS_FREE = """
Procedure {
    input = { amount = field.number{required = true} },
    function(input)
        State.set("seen", input.amount)
        return { amount = input.amount }
    end
}
"""


def run_in(tmp_path, directory_name, *extra_arguments):
    directory = tmp_path / directory_name
    directory.mkdir(exist_ok=True)
    procedure_file = directory / "pay.tac"
    procedure_file.write_text(TWO_APPROVALS_FREE)
    storage_directory = tmp_path / "storage"
    result = CliRunner().invoke(
        app,
        [
            "run",
            str(procedure_file),
            "--no-sandbox",
            "--storage",
            "file",
            "--storage-path",
            str(storage_directory),
            *extra_arguments,
        ],
    )
    return result, procedure_file, storage_directory


def test_run_offers_the_resume_flags():
    help_text = CliRunner().invoke(app, ["run", "--help"]).output
    for flag in ("--accept-changed-source", "--accept-changed-inputs", "--accept-unverified-state"):
        assert flag in help_text


def test_same_file_name_in_two_directories_keeps_two_separate_records(tmp_path):
    first, first_file, storage_directory = run_in(tmp_path, "a", "--param", "amount=5")
    second, second_file, _ = run_in(tmp_path, "b", "--param", "amount=7")
    assert first.exit_code == 0, first.output
    assert second.exit_code == 0, second.output
    first_record = storage_directory / f"{default_procedure_id_for_file(first_file)}.json"
    second_record = storage_directory / f"{default_procedure_id_for_file(second_file)}.json"
    assert first_record.exists() and second_record.exists()
    assert first_record != second_record
    assert json.loads(first_record.read_text())["state"]["seen"] == 5
    assert json.loads(second_record.read_text())["state"]["seen"] == 7


def test_a_tampered_record_stops_the_command_and_names_the_override(tmp_path):
    first, procedure_file, storage_directory = run_in(tmp_path, "a", "--param", "amount=5")
    assert first.exit_code == 0, first.output
    record = storage_directory / f"{default_procedure_id_for_file(procedure_file)}.json"
    saved = json.loads(record.read_text())
    saved["state"]["seen"] = 1000
    record.write_text(json.dumps(saved))

    refused, _, _ = run_in(tmp_path, "a", "--param", "amount=5")
    assert refused.exit_code != 0
    assert "--accept-unverified-state" in refused.output.replace("\n", "")
