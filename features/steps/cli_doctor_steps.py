"""
Step definitions for `tactus doctor` and for negative output checks.
"""

import subprocess
import sys

from behave import then, when


@when('I run "tactus doctor"')
def step_run_tactus_doctor(context):
    result = subprocess.run(
        [sys.executable, "-m", "tactus.cli.app", "doctor"],
        capture_output=True,
        text=True,
    )
    context.cli_returncode = result.returncode
    context.cli_stdout = result.stdout
    context.cli_stderr = result.stderr


@then('the output should not show "{text}"')
def step_output_should_not_show(context, text):
    output = context.cli_stdout + context.cli_stderr
    assert text.lower() not in output.lower(), f"Did not expect '{text}' in output:\n{output}"
