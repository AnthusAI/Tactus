"""
Step definitions for the declared input and output contract scenarios.
"""

from behave import given, then


@given("no terminal input is available")
def step_no_terminal_input(context):
    context.cli_input = ""


@then('the command output should contain "{text}"')
def step_command_output_should_contain(context, text):
    output = context.cli_stdout + context.cli_stderr
    assert text.lower() in output.lower(), f"Expected '{text}' in output:\n{output}"


@then('the command output should not contain "{text}"')
def step_command_output_should_not_contain(context, text):
    output = context.cli_stdout + context.cli_stderr
    assert text.lower() not in output.lower(), f"Did not expect '{text}' in output:\n{output}"
