import json
import tomllib
from pathlib import Path

import pytest

from tactus.adapters.aws_durable import lambda_handler as lambda_handler_module
from tactus.adapters.aws_durable.lambda_handler import (
    APPROVAL_HANDLER_ENVIRONMENT_VARIABLE,
    LAMBDA_TASK_ROOT_ENVIRONMENT_VARIABLE,
    PROCEDURE_PATH_ENVIRONMENT_VARIABLE,
    LambdaHandlerConfigurationError,
    build_handler_from_environment,
    resolve_approval_handler,
    resolve_procedure_path,
)
from tests.adapters.aws_durable import handler_notice_recorder
from tests.adapters.aws_durable.support import (
    ApprovalAnswerer,
    run_answering_approvals,
)

APPROVAL_PROCEDURE_SOURCE = """
Procedure {
    input = { topic = field.string{required = true} },
    output = { approved = field.boolean{required = true}, topic = field.string{required = true} },
    function(input)
        local approved = Human.approve({message = "Ship " .. input.topic .. "?", timeout = 3600, default = false})
        return { approved = approved, topic = input.topic }
    end
}
"""

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def procedure_file(tmp_path):
    procedure_path = tmp_path / "approval.tac"
    procedure_path.write_text(APPROVAL_PROCEDURE_SOURCE)
    return procedure_path


def test_missing_procedure_path_variable_is_a_clear_configuration_error():
    with pytest.raises(LambdaHandlerConfigurationError, match=PROCEDURE_PATH_ENVIRONMENT_VARIABLE):
        resolve_procedure_path({})


def test_nonexistent_procedure_path_is_a_clear_configuration_error(tmp_path):
    environment = {PROCEDURE_PATH_ENVIRONMENT_VARIABLE: str(tmp_path / "missing.tac")}
    with pytest.raises(LambdaHandlerConfigurationError, match="not a file"):
        resolve_procedure_path(environment)


def test_relative_procedure_path_resolves_against_the_lambda_task_root(procedure_file):
    environment = {
        PROCEDURE_PATH_ENVIRONMENT_VARIABLE: "approval.tac",
        LAMBDA_TASK_ROOT_ENVIRONMENT_VARIABLE: str(procedure_file.parent),
    }
    assert resolve_procedure_path(environment) == procedure_file


@pytest.mark.parametrize("reference", ["no_separator", ":callable", "module:"])
def test_malformed_approval_handler_reference_is_rejected(reference):
    with pytest.raises(LambdaHandlerConfigurationError, match="package.module:callable"):
        resolve_approval_handler(reference)


def test_unimportable_approval_handler_is_rejected():
    with pytest.raises(LambdaHandlerConfigurationError, match="Cannot load"):
        resolve_approval_handler("tactus_no_such_module:record")
    with pytest.raises(LambdaHandlerConfigurationError, match="Cannot load"):
        resolve_approval_handler(f"{handler_notice_recorder.__name__}:missing_attribute")


def test_non_callable_approval_handler_is_rejected():
    with pytest.raises(LambdaHandlerConfigurationError, match="not callable"):
        resolve_approval_handler(f"{handler_notice_recorder.__name__}:RECORDED_NOTICES")


def test_handler_builds_tactus_on_first_invocation_and_caches_it(procedure_file, monkeypatch):
    monkeypatch.setattr(lambda_handler_module, "_cached_handler", None)
    monkeypatch.delenv(PROCEDURE_PATH_ENVIRONMENT_VARIABLE, raising=False)
    assert callable(lambda_handler_module.handler)
    with pytest.raises(LambdaHandlerConfigurationError):
        lambda_handler_module.handler({}, None)

    monkeypatch.setenv(PROCEDURE_PATH_ENVIRONMENT_VARIABLE, str(procedure_file))
    built_handler = lambda_handler_module.environment_configured_handler()
    assert callable(built_handler)
    assert lambda_handler_module.environment_configured_handler() is built_handler


def test_importing_the_lambda_entry_points_does_not_load_the_tactus_runtime():
    import subprocess
    import sys

    probe = (
        "import sys\n"
        "import tactus.adapters.aws_durable.lambda_handler as plain\n"
        "import tactus.adapters.aws_durable.reactive_lambda_handler as reactive\n"
        "import tactus.adapters.aws_durable.reactive_forwarder\n"
        "import tactus.adapters.aws_durable.reactive_dynamodb_store\n"
        "assert callable(plain.handler) and callable(reactive.handler)\n"
        "print('tactus.core.runtime' in sys.modules)\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, timeout=120
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "False"


def test_environment_configured_handler_runs_procedure_and_delivers_notices_to_the_hook(
    procedure_file,
):
    handler_notice_recorder.RECORDED_NOTICES.clear()
    approval_answerer = ApprovalAnswerer(lambda notice: {"approved": True})
    environment = {
        PROCEDURE_PATH_ENVIRONMENT_VARIABLE: str(procedure_file),
        APPROVAL_HANDLER_ENVIRONMENT_VARIABLE: f"{handler_notice_recorder.__name__}:record_notice",
    }
    handler = build_handler_from_environment(
        environment, approval_handlers=[approval_answerer._record_notice]
    )

    result = run_answering_approvals(handler, approval_answerer, {"topic": "the 2.0 release"})

    assert result.status.value == "SUCCEEDED", result.error
    assert json.loads(result.result) == {"approved": True, "topic": "the 2.0 release"}
    assert len(handler_notice_recorder.RECORDED_NOTICES) == 1
    recorded_notice = handler_notice_recorder.RECORDED_NOTICES[0]
    assert recorded_notice.message == "Ship the 2.0 release?"
    assert recorded_notice.callback_id == approval_answerer.notices[0].callback_id


def test_bundled_example_85_loads_through_the_environment_handler():
    environment = {
        PROCEDURE_PATH_ENVIRONMENT_VARIABLE: str(
            REPOSITORY_ROOT / "examples" / "85-durable-long-running.tac"
        )
    }
    assert callable(build_handler_from_environment(environment))


def load_pyproject():
    with open(REPOSITORY_ROOT / "pyproject.toml", "rb") as pyproject_file:
        return tomllib.load(pyproject_file)


def test_base_dependencies_and_aws_extra_stay_free_of_the_durable_sdk():
    project = load_pyproject()["project"]
    base_dependencies = " ".join(project["dependencies"])
    assert "aws-durable" not in base_dependencies
    assert "boto3" not in base_dependencies
    assert project["optional-dependencies"]["aws"] == ["boto3>=1.28.0"]


def test_durable_sdk_lives_only_in_the_aws_durable_extra_and_testing_package_in_dev():
    optional_dependencies = load_pyproject()["project"]["optional-dependencies"]
    assert any(
        requirement.startswith("aws-durable-execution-sdk-python>=")
        for requirement in optional_dependencies["aws-durable"]
    )
    for extra_name, requirements in optional_dependencies.items():
        if extra_name in ("aws-durable", "dev"):
            continue
        assert not any("aws-durable" in requirement for requirement in requirements), extra_name
    assert any(
        requirement.startswith("aws-durable-execution-sdk-python-testing")
        for requirement in optional_dependencies["dev"]
    )


def test_lock_file_records_the_durable_sdk_and_its_extra():
    with open(REPOSITORY_ROOT / "poetry.lock", "rb") as lock_file:
        lock_data = tomllib.load(lock_file)
    locked_package_names = {package["name"] for package in lock_data["package"]}
    assert "aws-durable-execution-sdk-python" in locked_package_names
    assert "aws-durable-execution-sdk-python-testing" in locked_package_names
    assert "aws-durable" in lock_data["extras"]
