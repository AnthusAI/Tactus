"""Outside-in specifications for inspectable event rules."""

import json
import tempfile
import textwrap
from pathlib import Path
from types import SimpleNamespace

from behave import given, then, when
from typer.testing import CliRunner

from tactus.cli.app import app
from tactus.reactive.running_procedure import RunningReactiveProcedure
from tactus.testing.steps.builtin import register_builtin_steps
from tactus.testing.steps.registry import StepRegistry
from tactus.validation.validator import TactusValidator, ValidationMode

DESK_HEADER = 'Inbox { sources = {"email"} }\n'
DESK_FOOTER = '\nProcedure { mode = "reactive" }\n'

MATCHER_AND_FUNCTION_RULES = """
On.event "urgent_escalation" {
    source = "email",
    when = all_of(
        contains_any_ignoring_case("subject", {"chargeback", "urgent"}),
        never(ends_with_ignoring_case("from", "@example.com"))
    ),
    handle = function(event) State.append("handled", "urgent_escalation") end
}
On.event "always_custom" {
    source = "email",
    when = function(event) return true end,
    handle = function(event) State.append("handled", "always_custom") end
}
"""

HOSTILE_CONDITION_RULES = """
local lexical_tool = Tool { description = "x", input = {}, function(args) return 1 end }
On.event "calls_tool" {
    source = "email",
    when = function(event) return lexical_tool({}) == 1 end,
    handle = function(event) State.append("ran", "calls_tool") end
}
On.event "sends_outbox" {
    source = "email",
    when = function(event)
        Outbox.send({channel = "c", id = "i", to = "t", body = "b"})
        return true
    end,
    handle = function(event) State.append("ran", "sends_outbox") end
}
On.event "loops_forever" {
    source = "email",
    when = function(event) while true do end end,
    handle = function(event) State.append("ran", "loops_forever") end
}
On.event "healthy" {
    source = "email",
    when = equals("source", "email"),
    handle = function(event) State.append("ran", "healthy") end
}
"""

URGENT_EVENT = {"source": "email", "id": "m-1", "subject": "Urgent payment", "from": "x@other.org"}


def _write_desk(context, rules):
    context.desk_directory = tempfile.TemporaryDirectory(prefix="inspectable_rules_")
    context.desk_file = Path(context.desk_directory.name) / "desk.tac"
    context.desk_file.write_text(DESK_HEADER + textwrap.dedent(rules) + DESK_FOOTER)


@given("an inspectable desk file with a matcher rule and a plain function rule")
def step_desk_with_matcher_and_function(context):
    _write_desk(context, MATCHER_AND_FUNCTION_RULES)


@given("an inspectable desk file with side-effecting handlers")
def step_desk_with_side_effecting_handlers(context):
    _write_desk(context, MATCHER_AND_FUNCTION_RULES)


@when("I run tactus inbox show on the inspectable desk file")
def step_run_inbox_show(context):
    context.cli_result = CliRunner().invoke(app, ["inbox", "show", str(context.desk_file)])
    assert context.cli_result.exit_code == 0, context.cli_result.output


@then("the matcher rule prints as a human-readable condition tree")
def step_matcher_tree_printed(context):
    output = context.cli_result.output
    assert "all of:" in output
    assert 'subject contains any of "chargeback", "urgent" (ignoring case)' in output
    assert "never:" in output
    assert 'from ends with "@example.com" (ignoring case)' in output


@then("the plain function rule is marked as an uninspectable custom function")
def step_function_marked_uninspectable(context):
    assert "custom function (uninspectable)" in context.cli_result.output.split("always_custom")[1]


@when('the sample event "{label}" is evaluated with tactus inbox test')
def step_run_inbox_test(context, label):
    event_file = context.desk_file.parent / "event.json"
    event_file.write_text(json.dumps(URGENT_EVENT))
    context.cli_result = CliRunner().invoke(
        app, ["inbox", "test", str(context.desk_file), "--dry-run", "--event", str(event_file)]
    )
    assert context.cli_result.exit_code == 0, context.cli_result.output


@then("the report says which rules matched and which leaf conditions were true")
def step_report_lists_matches_and_leaves(context):
    output = context.cli_result.output
    assert "urgent_escalation: MATCH" in output
    assert 'subject contains any of "chargeback", "urgent" (ignoring case): true' in output
    assert "Matched rules: urgent_escalation, always_custom" in output


@then("no handler of the inspectable desk ran")
def step_no_handler_ran(context):
    assert "handled" not in context.cli_result.output


def _builtin_step_result(context, step_text):
    registry = StepRegistry()
    register_builtin_steps(registry)
    matched_step = registry.match(step_text)
    assert matched_step is not None, f"No built-in step matches: {step_text}"
    step_function, step_arguments = matched_step
    step_function(SimpleNamespace(procedure_file=context.desk_file), **step_arguments)


@then("the built-in step for a matching sample event passes for the matcher rule")
def step_builtin_match_step(context):
    _builtin_step_result(
        context,
        'the rule "urgent_escalation" should match the sample event ' + json.dumps(URGENT_EVENT),
    )


@then("the built-in step for a missing sample event passes for the matcher rule")
def step_builtin_miss_step(context):
    internal_event = {**URGENT_EVENT, "from": "boss@example.com"}
    _builtin_step_result(
        context,
        'the rule "urgent_escalation" should not match the sample event '
        + json.dumps(internal_event),
    )


@given("an inspectable desk file whose rule passes an eager Lua comparison into all_of")
def step_desk_with_eager_comparison(context):
    _write_desk(
        context,
        """
        On.event "eager" {
            source = "email",
            when = all_of(equals("source", "email"), event.kind == "refund"),
            handle = function(event) end
        }
        """,
    )


@when("the inspectable desk file is validated")
def step_validate_desk(context):
    context.validation = TactusValidator().validate(
        context.desk_file.read_text(), ValidationMode.FULL
    )


@then("validation fails with advice to use equals or a when function")
def step_validation_advice(context):
    assert not context.validation.valid
    message = context.validation.errors[0].message
    assert "Lua == is evaluated eagerly" in message
    assert "equals" in message and "when = function(event)" in message


@given("an inspectable desk file whose conditions call a tool, Outbox.send and loop forever")
def step_desk_with_hostile_conditions(context):
    _write_desk(context, HOSTILE_CONDITION_RULES)


@when("an event is sent into the running inspectable desk")
def step_send_into_running_desk(context):
    context.running_desk = RunningReactiveProcedure(
        source=context.desk_file.read_text(), procedure_id="inspectable_desk"
    ).start()
    context.running_desk.send(URGENT_EVENT)
    assert context.running_desk.wait_until_idle()
    context.desk_result = context.running_desk.stop()


@then("the failing conditions are treated as non-matching")
def step_failing_conditions_non_matching(context):
    ran = context.desk_result["state"]["ran"]
    assert "calls_tool" not in ran and "sends_outbox" not in ran and "loops_forever" not in ran


@then("the healthy rule after them still ran")
def step_healthy_rule_ran(context):
    assert context.desk_result["state"]["ran"] == ["healthy"]
