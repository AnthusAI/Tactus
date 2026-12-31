import sys

from typer.testing import CliRunner

from tactus.cli.app import app

runner = CliRunner()

PROCEDURE_WITH_SYNTAX_ERROR = """Procedure {
  output = { greeting = field.string{required = true}
  function(input)
"""

VALID_PROCEDURE = """Procedure {
  output = { greeting = field.string{required = true} },
  function(input)
    return { greeting = "hello" }
  end
}
"""


def test_run_refuses_a_file_that_fails_validation(tmp_path):
    procedure_file = tmp_path / "broken.tac"
    procedure_file.write_text(PROCEDURE_WITH_SYNTAX_ERROR)

    result = runner.invoke(app, ["run", str(procedure_file), "--no-sandbox"])

    assert result.exit_code == 1
    assert "Refusing to run a file that fails validation" in result.output


def test_run_executes_a_valid_file(tmp_path):
    procedure_file = tmp_path / "hello.tac"
    procedure_file.write_text(VALID_PROCEDURE)

    result = runner.invoke(app, ["run", str(procedure_file), "--no-sandbox"])

    assert result.exit_code == 0
    assert "hello" in result.output


def test_ide_names_the_extra_when_flask_is_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "tactus.ide", None)

    result = runner.invoke(app, ["ide", "--no-browser"])

    assert result.exit_code == 1
    assert "tactus[ide]" in result.output


def test_unmocked_agent_in_a_done_loop_fails_with_a_message_naming_the_agent(tmp_path):
    procedure_file = tmp_path / "loop.tac"
    procedure_file.write_text(
        'local done = require("tactus.tools.done")\n'
        'greeter = Agent { provider = "openai", model = "gpt-6-luna", '
        'system_prompt = "x", tools = {done} }\n'
        "Procedure { function(input)\n"
        '  repeat greeter() until Tool.called("done")\n'
        "end }\n"
        "Specification([[\nFeature: Loop\n  Scenario: ends\n    When the procedure runs\n"
        "    Then the procedure should complete successfully\n]])\n"
    )

    result = runner.invoke(app, ["test", str(procedure_file), "--mock"])

    assert "Agent 'greeter' was called" in result.output
    assert "has no mock" in result.output
