import importlib
import os
import pkgutil

import pytest

import tactus.stdlib.io
from tactus.policy.file_action_paths import path_as_policy_sees_it
from tactus.policy.procedure_code_library_actions import (
    FILE_READING_FUNCTION_NAMES,
    FILE_WRITING_FUNCTION_NAMES,
    FUNCTION_NAMES_THAT_TOUCH_NO_FILE,
    procedure_code_action_for_library_call,
)


@pytest.fixture
def project_directory(tmp_path):
    project = tmp_path / "project"
    (project / "reports").mkdir(parents=True)
    return project


def test_a_plain_relative_path_is_unchanged(project_directory):
    assert path_as_policy_sees_it("reports/summary.txt", project_directory) == "reports/summary.txt"


@pytest.mark.parametrize(
    "spelling",
    ["reports/../stray.txt", "./stray.txt", "reports//..//stray.txt", "reports/./../stray.txt"],
)
def test_every_spelling_of_a_file_reaches_policy_as_the_same_text(project_directory, spelling):
    assert path_as_policy_sees_it(spelling, project_directory) == "stray.txt"


def test_an_absolute_path_into_the_project_is_named_relative_to_it(project_directory):
    absolute_spelling = str(project_directory / "reports" / "summary.txt")
    assert path_as_policy_sees_it(absolute_spelling, project_directory) == "reports/summary.txt"


def test_a_path_that_leaves_the_project_is_named_by_its_resolved_absolute_path(project_directory):
    outside_file = project_directory.parent / "outside.txt"
    seen_path = path_as_policy_sees_it("reports/../../outside.txt", project_directory)
    assert seen_path == os.path.realpath(outside_file).replace(os.sep, "/")
    assert seen_path.startswith("/") or seen_path[1:3] == ":/"


def test_a_symbolic_link_is_named_by_where_it_leads(project_directory):
    outside_directory = project_directory.parent / "outside"
    outside_directory.mkdir()
    (project_directory / "reports" / "shortcut").symlink_to(outside_directory)
    seen_path = path_as_policy_sees_it("reports/shortcut/secret.txt", project_directory)
    assert seen_path == os.path.realpath(outside_directory / "secret.txt").replace(os.sep, "/")


def test_the_project_directory_itself_is_a_dot(project_directory):
    assert path_as_policy_sees_it("reports/..", project_directory) == "."


def test_a_sibling_directory_with_the_same_prefix_is_outside(project_directory):
    sibling_path = str(project_directory) + "-other/file.txt"
    assert path_as_policy_sees_it(sibling_path, project_directory).endswith(
        "project-other/file.txt"
    )


def test_library_calls_are_decided_on_the_normalised_path(project_directory):
    file_action = procedure_code_action_for_library_call(
        "tactus.io.file", "write", ["reports/../stray.txt", "text"], str(project_directory)
    )
    assert file_action.input_arguments == {"path": "stray.txt"}


@pytest.mark.parametrize(
    "module_name, function_name",
    [("tactus.io.excel", "sheets"), ("tactus.io.hdf5", "list")],
)
def test_listing_what_a_data_file_contains_is_a_file_read(
    project_directory, module_name, function_name
):
    file_action = procedure_code_action_for_library_call(
        module_name, function_name, ["data.bin"], str(project_directory)
    )
    assert file_action.action_name == "file.read"
    assert file_action.input_arguments == {"path": "data.bin"}


def test_every_function_the_io_library_exports_is_classified():
    classified_function_names = (
        FILE_READING_FUNCTION_NAMES
        | FILE_WRITING_FUNCTION_NAMES
        | FUNCTION_NAMES_THAT_TOUCH_NO_FILE
    )
    unclassified_functions = []
    for module_info in pkgutil.iter_modules(tactus.stdlib.io.__path__):
        try:
            io_module = importlib.import_module(f"tactus.stdlib.io.{module_info.name}")
        except ImportError:
            continue
        for exported_name in getattr(io_module, "__tactus_exports__", []):
            if exported_name not in classified_function_names:
                unclassified_functions.append(f"{module_info.name}.{exported_name}")
    assert unclassified_functions == []
