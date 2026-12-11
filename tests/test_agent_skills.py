from pathlib import Path

import pytest

from tactus.validation.validator import TactusValidator

AGENT_SKILLS_DIRECTORY = Path(__file__).resolve().parent.parent / "agent-skills"
SKILL_DIRECTORIES = sorted(path.parent for path in AGENT_SKILLS_DIRECTORY.glob("*/SKILL.md"))
EXAMPLE_PROCEDURES = sorted(AGENT_SKILLS_DIRECTORY.glob("*/*.tac"))


def test_there_is_at_least_one_skill_with_an_example_procedure():
    assert SKILL_DIRECTORIES
    assert EXAMPLE_PROCEDURES


@pytest.mark.parametrize("skill_directory", SKILL_DIRECTORIES, ids=lambda path: path.name)
def test_a_skill_declares_its_name_and_when_to_use_it(skill_directory: Path):
    skill_text = (skill_directory / "SKILL.md").read_text()
    front_matter = skill_text.split("---")[1]

    assert f"name: {skill_directory.name}" in front_matter
    assert "description:" in front_matter


@pytest.mark.parametrize("example_procedure", EXAMPLE_PROCEDURES, ids=lambda path: path.name)
def test_the_example_procedure_a_skill_teaches_from_is_valid(example_procedure: Path):
    validation_result = TactusValidator().validate_file(str(example_procedure))

    assert [str(error.message) for error in validation_result.errors] == []


@pytest.mark.parametrize("example_procedure", EXAMPLE_PROCEDURES, ids=lambda path: path.name)
def test_the_example_procedure_a_skill_teaches_from_passes_its_specification(
    example_procedure: Path,
):
    from tactus.testing.test_runner import TactusTestRunner

    validation_result = TactusValidator().validate_file(str(example_procedure))
    runner = TactusTestRunner(example_procedure, mock_tools=None, mocked=True)
    runner.setup(
        validation_result.registry.gherkin_specifications,
        custom_steps_dict=validation_result.registry.custom_steps,
    )
    try:
        test_result = runner.run_tests(parallel=False)
    finally:
        runner.cleanup()

    assert test_result.total_scenarios > 0
    assert test_result.failed_scenarios == 0
