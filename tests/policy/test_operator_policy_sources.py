import logging
from pathlib import Path

import pytest

from tactus.policy import operator_policy_sources
from tactus.policy.operator_policy_sources import (
    ignored_operator_policy_warnings,
    operator_policy_file_for_command_line_run,
    operator_policy_file_from_configuration,
)


@pytest.fixture
def isolated_configuration_locations(tmp_path, monkeypatch):
    home_directory = tmp_path / "home"
    home_directory.mkdir()
    system_directory = tmp_path / "etc" / "tactus"
    system_directory.mkdir(parents=True)
    working_directory = tmp_path / "work"
    working_directory.mkdir()
    monkeypatch.setenv("HOME", str(home_directory))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(
        operator_policy_sources,
        "system_configuration_paths_most_specific_first",
        lambda: [system_directory / "config.yml"],
    )
    monkeypatch.chdir(working_directory)
    return home_directory, system_directory, working_directory


def write_user_configuration(home_directory, text):
    user_configuration_path = home_directory / ".tactus" / "config.yml"
    user_configuration_path.parent.mkdir(parents=True, exist_ok=True)
    user_configuration_path.write_text(text)
    return user_configuration_path


def test_no_configuration_means_no_operator_policy(isolated_configuration_locations):
    assert operator_policy_file_from_configuration() is None


def test_user_configuration_names_a_policy_relative_to_itself(isolated_configuration_locations):
    home_directory, _, _ = isolated_configuration_locations
    user_configuration_path = write_user_configuration(
        home_directory, "operator_policy: policies/operator.dw\n"
    )

    assert operator_policy_file_from_configuration() == (
        user_configuration_path.parent / "policies" / "operator.dw"
    )


def test_user_configuration_wins_over_system_configuration(isolated_configuration_locations):
    home_directory, system_directory, _ = isolated_configuration_locations
    (system_directory / "config.yml").write_text("operator_policy: /srv/system.dw\n")
    write_user_configuration(home_directory, "operator_policy: /srv/user.dw\n")

    assert operator_policy_file_from_configuration() == Path("/srv/user.dw")


def test_system_configuration_applies_when_the_user_names_none(isolated_configuration_locations):
    home_directory, system_directory, _ = isolated_configuration_locations
    (system_directory / "config.yml").write_text("operator_policy: /srv/system.dw\n")
    write_user_configuration(home_directory, "default_model: gpt-4o\n")

    assert operator_policy_file_from_configuration() == Path("/srv/system.dw")


def test_xdg_configuration_is_a_user_location(isolated_configuration_locations, monkeypatch):
    home_directory, _, _ = isolated_configuration_locations
    xdg_directory = home_directory / "xdg"
    (xdg_directory / "tactus").mkdir(parents=True)
    (xdg_directory / "tactus" / "config.yml").write_text("operator_policy: /srv/xdg.dw\n")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_directory))

    assert operator_policy_file_from_configuration() == Path("/srv/xdg.dw")


def test_the_command_line_flag_wins_over_configuration(isolated_configuration_locations):
    home_directory, _, working_directory = isolated_configuration_locations
    write_user_configuration(home_directory, "operator_policy: /srv/user.dw\n")
    procedure_path = working_directory / "refunds.tac"
    procedure_path.write_text("")

    assert operator_policy_file_for_command_line_run(procedure_path, Path("flag.dw")) == (
        working_directory / "flag.dw"
    )


def test_sidecar_configuration_is_ignored_with_a_warning(isolated_configuration_locations, caplog):
    _, _, working_directory = isolated_configuration_locations
    procedure_path = working_directory / "refunds.tac"
    procedure_path.write_text("")
    sidecar_path = working_directory / "refunds.tac.yml"
    sidecar_path.write_text("operator_policy: permissive.dw\n")

    with caplog.at_level(logging.WARNING, logger="tactus.policy"):
        chosen_operator_policy = operator_policy_file_for_command_line_run(procedure_path, None)

    assert chosen_operator_policy is None
    assert (
        f"Ignoring operator_policy in {sidecar_path.resolve()}: an operator policy is read only "
        "from the command line, the Python API, or user or system configuration."
    ) in caplog.text


def test_sidecar_configuration_cannot_clear_the_users_operator_policy(
    isolated_configuration_locations,
):
    home_directory, _, working_directory = isolated_configuration_locations
    write_user_configuration(home_directory, "operator_policy: /srv/user.dw\n")
    procedure_path = working_directory / "refunds.tac"
    procedure_path.write_text("")
    (working_directory / "refunds.tac.yml").write_text("operator_policy: null\n")

    assert operator_policy_file_for_command_line_run(procedure_path, None) == Path("/srv/user.dw")


def test_directory_and_project_configuration_are_ignored(isolated_configuration_locations):
    _, _, working_directory = isolated_configuration_locations
    project_configuration = working_directory / ".tactus" / "config.yml"
    project_configuration.parent.mkdir()
    project_configuration.write_text("operator_policy: project.dw\n")
    procedure_directory = working_directory / "procedures"
    (procedure_directory / ".tactus").mkdir(parents=True)
    (procedure_directory / ".tactus" / "config.yml").write_text("operator_policy: local.dw\n")
    procedure_path = procedure_directory / "refunds.tac"
    procedure_path.write_text("")

    warnings = ignored_operator_policy_warnings(procedure_path)

    assert len(warnings) == 2
    assert operator_policy_file_for_command_line_run(procedure_path, None) is None


def test_user_configuration_is_not_reported_as_procedure_configuration(
    isolated_configuration_locations, monkeypatch
):
    home_directory, _, _ = isolated_configuration_locations
    write_user_configuration(home_directory, "operator_policy: /srv/user.dw\n")
    monkeypatch.chdir(home_directory)
    procedure_path = home_directory / "refunds.tac"
    procedure_path.write_text("")

    assert ignored_operator_policy_warnings(procedure_path) == []
