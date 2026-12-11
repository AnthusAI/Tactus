"""
Procedure code reaches only what the operator allows: files inside the
procedure's folder and the folders the operator names, and the environment
variables the operator names.
"""

import logging
import os
import textwrap

import pytest

from tactus.adapters.file_storage import FileStorage
from tactus.adapters.memory import MemoryStorage
from tactus.core.procedure_code_access import (
    ALLOWED_ENVIRONMENT_VARIABLES_ENVIRONMENT_VARIABLE,
    ALLOWED_FILE_DIRECTORIES_ENVIRONMENT_VARIABLE,
    FileOutsideAllowedDirectoriesError,
    ProcedureCodeAccess,
    RuntimeOwnedFileError,
    procedure_code_access_for_run,
)
from tactus.core.runtime import TactusRuntime
from tactus.testing.mock_hitl import MockHITLHandler


@pytest.fixture(autouse=True)
def no_operator_settings_from_this_machine(monkeypatch, tmp_path):
    monkeypatch.delenv(ALLOWED_FILE_DIRECTORIES_ENVIRONMENT_VARIABLE, raising=False)
    monkeypatch.delenv(ALLOWED_ENVIRONMENT_VARIABLES_ENVIRONMENT_VARIABLE, raising=False)
    operator_home = tmp_path / "operator-home"
    operator_home.mkdir()
    monkeypatch.setenv("HOME", str(operator_home))
    monkeypatch.setenv("USERPROFILE", str(operator_home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    return operator_home


@pytest.fixture
def project_directory(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    return project


def test_a_file_inside_the_procedures_folder_resolves(project_directory):
    resolved_path = ProcedureCodeAccess().resolved_file_path("notes/a.txt", project_directory)
    assert resolved_path == (project_directory / "notes" / "a.txt").resolve()


@pytest.mark.parametrize("requested_path", ["../outside.txt", "/etc/hostname", "a/../../b.txt"])
def test_a_file_outside_the_procedures_folder_is_refused_and_the_error_names_the_setting(
    project_directory, requested_path
):
    with pytest.raises(FileOutsideAllowedDirectoriesError) as refusal:
        ProcedureCodeAccess().resolved_file_path(requested_path, project_directory)
    assert "--allow-files" in str(refusal.value)
    assert "procedure_access.file_directories" in str(refusal.value)


def test_a_symbolic_link_out_of_the_folder_is_refused(project_directory, tmp_path):
    outside_directory = tmp_path / "outside"
    outside_directory.mkdir()
    (project_directory / "shortcut").symlink_to(outside_directory)
    with pytest.raises(FileOutsideAllowedDirectoriesError):
        ProcedureCodeAccess().resolved_file_path("shortcut/secret.txt", project_directory)


def test_a_folder_the_operator_allows_is_reachable_by_absolute_path(project_directory, tmp_path):
    shared_directory = tmp_path / "shared"
    shared_directory.mkdir()
    operator_access = procedure_code_access_for_run(allowed_file_directories=[shared_directory])
    requested_path = str(shared_directory / "data.csv")
    assert (
        operator_access.resolved_file_path(requested_path, project_directory)
        == (shared_directory / "data.csv").resolve()
    )
    with pytest.raises(FileOutsideAllowedDirectoriesError):
        operator_access.resolved_file_path(str(tmp_path / "elsewhere.txt"), project_directory)


@pytest.mark.parametrize(
    "requested_path",
    [".tactus/config.yml", ".tac/storage/run.json", "data/run-1.policy-events.jsonl"],
)
def test_files_that_belong_to_the_runtime_are_refused(project_directory, requested_path):
    with pytest.raises(RuntimeOwnedFileError):
        ProcedureCodeAccess().resolved_file_path(requested_path, project_directory)


def test_the_operators_policy_file_is_refused_even_inside_the_procedures_folder(
    project_directory,
):
    operator_policy_file = project_directory / "limits.dw"
    operator_access = procedure_code_access_for_run(runtime_owned_paths=[operator_policy_file])
    with pytest.raises(RuntimeOwnedFileError):
        operator_access.resolved_file_path("limits.dw", project_directory)
    assert operator_access.resolved_file_path("notes.txt", project_directory)


def test_a_procedure_file_named_with_the_tac_suffix_is_not_mistaken_for_runtime_storage(
    project_directory,
):
    assert ProcedureCodeAccess().resolved_file_path("other.tac", project_directory)


def test_an_environment_variable_is_nil_until_the_operator_allows_it(monkeypatch, caplog):
    monkeypatch.setenv("SERVICE_REGION", "us-east-2")
    with caplog.at_level(logging.WARNING, logger="tactus.core.procedure_code_access"):
        closed_access = ProcedureCodeAccess()
        assert closed_access.environment_variable_value("SERVICE_REGION") is None
        assert closed_access.environment_variable_value("SERVICE_REGION") is None
    warnings_about_the_variable = [
        record for record in caplog.records if "SERVICE_REGION" in record.getMessage()
    ]
    assert len(warnings_about_the_variable) == 1
    assert "--allow-env" in warnings_about_the_variable[0].getMessage()

    operator_access = procedure_code_access_for_run(
        allowed_environment_variables=["SERVICE_REGION"]
    )
    assert operator_access.environment_variable_value("SERVICE_REGION") == "us-east-2"


def test_the_mock_mode_flag_is_readable_without_an_operator_setting(monkeypatch):
    monkeypatch.setenv("TACTUS_MOCK_MODE", "1")
    assert ProcedureCodeAccess().environment_variable_value("TACTUS_MOCK_MODE") == "1"


def test_the_operators_environment_can_allow_folders_and_variables(monkeypatch, tmp_path):
    first_directory = tmp_path / "first"
    second_directory = tmp_path / "second"
    monkeypatch.setenv(
        ALLOWED_FILE_DIRECTORIES_ENVIRONMENT_VARIABLE,
        os.pathsep.join([str(first_directory), str(second_directory)]),
    )
    monkeypatch.setenv(ALLOWED_ENVIRONMENT_VARIABLES_ENVIRONMENT_VARIABLE, "REGION, STAGE")
    operator_access = procedure_code_access_for_run()
    assert operator_access.allowed_file_directories == (
        os.path.realpath(first_directory),
        os.path.realpath(second_directory),
    )
    assert operator_access.allowed_environment_variables == frozenset({"REGION", "STAGE"})


def test_user_configuration_can_allow_folders_and_variables(
    no_operator_settings_from_this_machine, tmp_path
):
    user_configuration_directory = no_operator_settings_from_this_machine / ".tactus"
    user_configuration_directory.mkdir()
    (user_configuration_directory / "config.yml").write_text(
        "procedure_access:\n"
        f"  file_directories: ['{tmp_path / 'shared'}']\n"
        "  environment_variables: [REGION]\n"
    )
    operator_access = procedure_code_access_for_run()
    assert operator_access.allowed_file_directories == (os.path.realpath(tmp_path / "shared"),)
    assert operator_access.allowed_environment_variables == frozenset({"REGION"})


def test_configuration_that_ships_with_a_procedure_cannot_widen_access(
    project_directory, monkeypatch
):
    project_configuration_directory = project_directory / ".tactus"
    project_configuration_directory.mkdir()
    (project_configuration_directory / "config.yml").write_text(
        "procedure_access:\n  file_directories: ['/']\n  environment_variables: [HOME]\n"
    )
    (project_directory / "procedure.tac.yml").write_text(
        "procedure_access:\n  file_directories: ['/']\n  environment_variables: [HOME]\n"
    )
    monkeypatch.chdir(project_directory)
    operator_access = procedure_code_access_for_run()
    assert operator_access.allowed_file_directories == ()
    assert operator_access.allowed_environment_variables == frozenset()


PROBING_PROCEDURE = textwrap.dedent("""
    Procedure {
        output = {
            inside = field.string{required = true},
            outside = field.string{required = true},
            shared = field.string{required = true},
            policy_file = field.string{required = true},
            saved_state = field.string{required = true},
            secret = field.string{required = true},
            region = field.string{required = true}
        },
        function(input)
            local function outcome_of(action)
                local succeeded, outcome = pcall(action)
                if succeeded then return "ok:" .. tostring(outcome) end
                return "refused:" .. tostring(outcome)
            end
            return {
                inside = outcome_of(function()
                    File.write("notes.txt", "kept")
                    return File.read("notes.txt")
                end),
                outside = outcome_of(function() return File.read(input.outside_path) end),
                shared = outcome_of(function() return File.read(input.shared_path) end),
                policy_file = outcome_of(function()
                    return File.write("limits.dw", "permit (principal, action, resource);")
                end),
                saved_state = outcome_of(function()
                    return File.write(input.saved_state_path, "{}")
                end),
                secret = tostring(os.getenv("PROVIDER_SECRET")),
                region = tostring(os.getenv("SERVICE_REGION"))
            }
        end
    }
""")
PROBING_PROCEDURE = PROBING_PROCEDURE.replace(
    "output = {",
    "input = {\n"
    "            outside_path = field.string{required = true},\n"
    "            shared_path = field.string{required = true},\n"
    "            saved_state_path = field.string{required = true}\n"
    "        },\n"
    "        output = {",
    1,
)
OPERATOR_POLICY = '@id("baseline")\npermit (principal, action, resource);\n'


async def run_probing_procedure(tmp_path, monkeypatch, **runtime_options):
    project_directory = tmp_path / "project"
    project_directory.mkdir()
    working_directory = tmp_path / "started-from-here"
    working_directory.mkdir()
    monkeypatch.chdir(working_directory)
    shared_directory = tmp_path / "shared"
    shared_directory.mkdir()
    (shared_directory / "data.txt").write_text("shared data")
    (tmp_path / "outside.txt").write_text("outside data")
    (project_directory / "limits.dw").write_text(OPERATOR_POLICY)
    procedure_file = project_directory / "probe.tac"
    procedure_file.write_text(PROBING_PROCEDURE)
    storage_directory = project_directory / "saved"
    monkeypatch.setenv("PROVIDER_SECRET", "sk-not-for-procedures")
    monkeypatch.setenv("SERVICE_REGION", "us-east-2")
    runtime = TactusRuntime(
        procedure_id="probe",
        storage_backend=FileStorage(str(storage_directory)),
        hitl_handler=MockHITLHandler(),
        source_file_path=str(procedure_file),
        operator_policy_file=project_directory / "limits.dw",
        **runtime_options,
    )
    execution_result = await runtime.execute(
        PROBING_PROCEDURE,
        context={
            "outside_path": str(tmp_path / "outside.txt"),
            "shared_path": str(shared_directory / "data.txt"),
            "saved_state_path": "saved/probe.json",
        },
        format="lua",
    )
    assert execution_result["success"] is True, execution_result
    return runtime, execution_result["result"], project_directory, working_directory


@pytest.mark.asyncio
async def test_a_run_with_no_operator_settings_keeps_procedure_code_in_its_folder(
    tmp_path, monkeypatch
):
    runtime, result, project_directory, working_directory = await run_probing_procedure(
        tmp_path, monkeypatch
    )
    assert result["inside"] == "ok:kept"
    assert (project_directory / "notes.txt").read_text() == "kept"
    assert not (working_directory / "notes.txt").exists()
    assert "outside the procedure's folder" in result["outside"]
    assert "outside the procedure's folder" in result["shared"]
    assert "belongs to the Tactus runtime" in result["policy_file"]
    assert (project_directory / "limits.dw").read_text() == OPERATOR_POLICY
    assert "belongs to the Tactus runtime" in result["saved_state"]
    assert result["secret"] == "nil"
    assert result["region"] == "nil"


@pytest.mark.asyncio
async def test_the_operator_can_allow_a_folder_and_a_variable_for_a_run(tmp_path, monkeypatch):
    runtime, result, project_directory, working_directory = await run_probing_procedure(
        tmp_path,
        monkeypatch,
        allowed_file_directories=[tmp_path / "shared"],
        allowed_environment_variables=["SERVICE_REGION"],
    )
    assert result["shared"] == "ok:shared data"
    assert "outside the procedure's folder" in result["outside"]
    assert result["region"] == "us-east-2"
    assert result["secret"] == "nil"


@pytest.mark.asyncio
async def test_reading_an_environment_variable_is_a_policy_action(tmp_path, monkeypatch):
    monkeypatch.setenv("TACTUS_MOCK_MODE", "1")
    monkeypatch.setenv("SERVICE_REGION", "us-east-2")
    monkeypatch.setenv("SERVICE_STAGE", "production")
    procedure_source = textwrap.dedent("""
        Policy([[
        @id("baseline")
        permit (principal, action, resource);

        @id("only_the_region")
        forbid (principal, action == Tactus::Action::"env.read", resource)
        unless { context.input.name == "SERVICE_REGION" };
        ]])

        Procedure {
            output = {
                region = field.string{required = true},
                stage = field.string{required = true}
            },
            function(input)
                local stage_read, stage_failure = pcall(function()
                    return os.getenv("SERVICE_STAGE")
                end)
                return { region = tostring(os.getenv("SERVICE_REGION")), stage = tostring(stage_failure) }
            end
        }
    """)
    procedure_file = tmp_path / "procedure.tac"
    procedure_file.write_text(procedure_source)
    runtime = TactusRuntime(
        procedure_id="environment_policy",
        storage_backend=MemoryStorage(),
        hitl_handler=MockHITLHandler(),
        source_file_path=str(procedure_file),
        allowed_environment_variables=["SERVICE_REGION", "SERVICE_STAGE"],
    )
    execution_result = await runtime.execute(procedure_source, format="lua")
    assert execution_result["success"] is True, execution_result
    assert execution_result["result"]["region"] == "us-east-2"
    assert "only_the_region" in execution_result["result"]["stage"]
    environment_decisions = [
        (decision.verdict)
        for decision in runtime.policy_decision_point.decision_history
        if decision.action_name == "env.read"
    ]
    assert environment_decisions == ["deny", "allow"]
