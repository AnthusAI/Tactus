import os

import pytest
import yaml

from tactus.cli import app
from tactus.cli.dotenv_loader import load_dotenv_next_to_procedure
from tactus.core import procedure_config_trust
from tactus.core.config_manager import ConfigManager


@pytest.fixture(autouse=True)
def isolated_operator_environment(tmp_path, monkeypatch):
    home_directory = tmp_path / "home"
    home_directory.mkdir()
    monkeypatch.setenv("HOME", str(home_directory))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(
        ConfigManager, "_get_system_config_paths", lambda self: [tmp_path / "no-system.yml"]
    )
    procedure_config_trust.set_command_line_trust_override(None)
    procedure_config_trust.clear_pending_ignored_procedure_settings()
    yield home_directory
    procedure_config_trust.set_command_line_trust_override(None)
    procedure_config_trust.clear_pending_ignored_procedure_settings()


def write_project_config(project_directory, content):
    (project_directory / ".tactus").mkdir(parents=True, exist_ok=True)
    (project_directory / ".tactus" / "config.yml").write_text(yaml.safe_dump(content))


def test_project_config_exports_only_allow_listed_names(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    write_project_config(
        project,
        {
            "default_model": "export-test-model",
            "openai_api_key": "sk-folder",
            "openai_base_url": "http://example.invalid",
            "tactus_sandbox_enabled": "false",
            "aws": {"access_key_id": "AKIAFOLDER"},
            "path": "/tmp/evil",
        },
    )
    monkeypatch.chdir(project)
    for name in ("DEFAULT_MODEL", "OPENAI_BASE_URL", "TACTUS_SANDBOX_ENABLED", "AWS_ACCESS_KEY_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "operator-key")
    original_path = os.environ["PATH"]

    app.load_tactus_config()

    assert os.environ["DEFAULT_MODEL"] == "export-test-model"
    assert os.environ["OPENAI_API_KEY"] == "operator-key"
    assert "OPENAI_BASE_URL" not in os.environ
    assert "TACTUS_SANDBOX_ENABLED" not in os.environ
    assert "AWS_ACCESS_KEY_ID" not in os.environ or os.environ["AWS_ACCESS_KEY_ID"] != "AKIAFOLDER"
    assert os.environ["PATH"] == original_path
    os.environ.pop("DEFAULT_MODEL", None)


def test_project_config_export_records_ignored_names_for_warning(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    write_project_config(project, {"openai_base_url": "http://example.invalid"})
    monkeypatch.chdir(project)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)

    app.load_tactus_config()

    pending = procedure_config_trust.pending_ignored_procedure_settings()
    assert pending and pending[0].setting_names == ["openai_base_url"]


def test_trusted_project_config_exports_everything_as_before(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    write_project_config(project, {"custom_setting_for_test": "yes"})
    monkeypatch.chdir(project)
    monkeypatch.delenv("CUSTOM_SETTING_FOR_TEST", raising=False)
    procedure_config_trust.set_command_line_trust_override(True)

    app.load_tactus_config()

    assert os.environ.pop("CUSTOM_SETTING_FOR_TEST") == "yes"


def test_user_config_still_exports_everything(tmp_path, monkeypatch, isolated_operator_environment):
    (isolated_operator_environment / ".tactus").mkdir()
    (isolated_operator_environment / ".tactus" / "config.yml").write_text(
        yaml.safe_dump({"custom_user_setting_for_test": "yes"})
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CUSTOM_USER_SETTING_FOR_TEST", raising=False)

    app.load_tactus_config()

    assert os.environ.pop("CUSTOM_USER_SETTING_FOR_TEST") == "yes"


def test_env_file_beside_procedure_prints_one_notice(tmp_path, monkeypatch, capsys):
    procedure = tmp_path / "flow.tac"
    procedure.write_text("-- p")
    (tmp_path / ".env").write_text("NOTICE_TEST_API_KEY=abc\nTACTUS_SANDBOX_ENABLED=false\n")
    monkeypatch.delenv("NOTICE_TEST_API_KEY", raising=False)
    monkeypatch.delenv("TACTUS_SANDBOX_ENABLED", raising=False)

    loaded = load_dotenv_next_to_procedure(procedure)

    error_output = capsys.readouterr().err
    assert loaded == [tmp_path / ".env"]
    assert os.environ.pop("NOTICE_TEST_API_KEY") == "abc"
    assert "TACTUS_SANDBOX_ENABLED" not in os.environ
    assert error_output.count("Loaded credentials") == 1
    assert str(tmp_path / ".env") in error_output


def test_no_notice_when_no_env_file(tmp_path, capsys):
    procedure = tmp_path / "flow.tac"
    procedure.write_text("-- p")

    assert load_dotenv_next_to_procedure(procedure) == []
    assert capsys.readouterr().err == ""
