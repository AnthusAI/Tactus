"""
Step definitions for run ids, resuming runs and traces written by `tactus run`.

Each scenario runs the real command line in its own temporary folder, so `.tac/storage` is the
folder the scenario made.
"""

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from behave import given, then, when

ADDING_PROCEDURE = """Procedure {
    input = {
        n = field.number{required = true},
    },
    output = {
        total = field.number{required = true},
    },
    function(input)
        local total = Step.checkpoint(function()
            local running = 0
            for i = 1, input.n do
                running = running + i
            end
            return running
        end)
        return {total = total}
    end
}
"""

FAILING_PROCEDURE = """Procedure {
    input = {
        fail = field.boolean{required = true},
    },
    output = {
        ok = field.string{required = false},
    },
    function(input)
        Step.checkpoint(function() return "first" end)
        local second = Step.checkpoint(function()
            if input.fail then error("asked to fail") end
            return "done"
        end)
        return {ok = second}
    end
}
"""

RUN_ID_PATTERN = re.compile(r"Run id: (\S+)")


def run_tactus_in_project_folder(context, *arguments):
    completed = subprocess.run(
        [sys.executable, "-m", "tactus.cli.app", *arguments],
        capture_output=True,
        text=True,
        cwd=context.project_folder,
        stdin=subprocess.DEVNULL,
    )
    context.cli_returncode = completed.returncode
    context.cli_stdout = completed.stdout
    context.cli_stderr = completed.stderr
    context.run_outputs = getattr(context, "run_outputs", [])
    context.run_outputs.append(completed.stdout + completed.stderr)
    return completed.stdout + completed.stderr


def run_id_printed_in(output):
    found = RUN_ID_PATTERN.search(output)
    assert found, f"No run id in output:\n{output}"
    return found.group(1)


@given("a Tactus project folder")
def step_project_folder(context):
    context.project_folder_handle = tempfile.TemporaryDirectory()
    context.project_folder = Path(context.project_folder_handle.name)
    context.run_outputs = []
    context.add_cleanup(context.project_folder_handle.cleanup)


@given("a procedure that adds up 1 to n with a saved step")
def step_adding_procedure(context):
    (context.project_folder / "adder.tac").write_text(ADDING_PROCEDURE)


@given("a procedure that fails when asked to")
def step_failing_procedure(context):
    (context.project_folder / "flaky.tac").write_text(FAILING_PROCEDURE)


@when("I run the procedure with n={n:d}")
def step_run_adder(context, n):
    run_tactus_in_project_folder(context, "run", "adder.tac", "--param", f"n={n}", "--no-sandbox")


@when("I run the failing procedure with fail={fail}")
def step_run_failing(context, fail):
    run_tactus_in_project_folder(
        context, "run", "flaky.tac", "--param", f"fail={fail}", "--no-sandbox"
    )


@when("I list the runs")
def step_list_runs(context):
    context.run_list_output = run_tactus_in_project_folder(context, "runs")


@when("I show the trace of the first run")
def step_show_trace(context):
    first_run_id = run_id_printed_in(context.run_outputs[0])
    context.trace_output = run_tactus_in_project_folder(context, "trace-show", first_run_id)


@when("I resume the first run")
def step_resume_first_run(context):
    first_run_id = run_id_printed_in(context.run_outputs[0])
    run_tactus_in_project_folder(context, "resume", first_run_id, "--no-sandbox")


@then("the resumed run kept the first run's id")
def step_resumed_kept_id(context):
    assert run_id_printed_in(context.run_outputs[0]) == run_id_printed_in(context.run_outputs[-1])


@then("the first run printed the result {total:d}")
def step_first_result(context, total):
    assert f"'total': {total}" in context.run_outputs[0], context.run_outputs[0]


@then("the second run printed the result {total:d}")
def step_second_result(context, total):
    assert f"'total': {total}" in context.run_outputs[1], context.run_outputs[1]


@then("the two runs printed different run ids")
def step_different_run_ids(context):
    assert run_id_printed_in(context.run_outputs[0]) != run_id_printed_in(context.run_outputs[1])


@then("the run list shows both run ids as COMPLETED")
def step_run_list(context):
    flattened = re.sub(r"[\s│┃┏┓┗┛┡┩━─╇┳┻┼]+", " ", context.run_list_output)
    for run_output in context.run_outputs[:2]:
        assert run_id_printed_in(run_output) in context.run_list_output, context.run_list_output
    assert flattened.count("COMPLETED") >= 2 or context.run_list_output.count("COMPLE") >= 2


@then("the trace shows the saved step at the line of the checkpoint call")
def step_trace_line(context):
    assert "adder.tac:9" in context.trace_output, context.trace_output
    assert "explicit_checkpoint" in context.trace_output


@then("the second run resumed the first run")
def step_second_resumed_first(context):
    assert "Resuming run" in context.run_outputs[1], context.run_outputs[1]
    assert run_id_printed_in(context.run_outputs[0]) == run_id_printed_in(context.run_outputs[1])


@then("the saved procedure state says COMPLETED")
def step_state_completed(context):
    state_file = context.project_folder / ".tac" / "storage" / "cli-adder.json"
    assert json.loads(state_file.read_text())["status"] == "COMPLETED"
