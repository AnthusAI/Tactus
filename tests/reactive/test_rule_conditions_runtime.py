import textwrap

import pytest

from tactus.reactive.rule_condition_guard import (
    RuleConditionPurityError,
    evaluating_rule_condition,
    refuse_while_evaluating_rule_condition,
)
from tactus.reactive.rule_inspection import load_reactive_rules
from tactus.reactive.running_procedure import RunningReactiveProcedure
from tests.reactive.reactive_test_support import email_event


def _write(tmp_path, body: str):
    procedure_file = tmp_path / "desk.tac"
    procedure_file.write_text(
        'Inbox { sources = {"email"} }\n'
        + textwrap.dedent(body)
        + '\nProcedure { mode = "reactive" }\n'
    )
    return procedure_file


def _rule(name: str, when: str) -> str:
    return (
        f'On.event "{name}" {{ source = "email", when = {when}, '
        f'handle = function(event) State.append("ran", "{name}") end }}\n'
    )


def test_matcher_rules_decide_which_handlers_run(tmp_path):
    procedure_file = _write(
        tmp_path,
        _rule("by_name", 'contains_any_ignoring_case("subject", {"refund"})')
        + _rule("by_reference", "starts_with_ignoring_case(event.subject, 're:')").replace(
            "'re:'", '"re:"'
        )
        + _rule("never_internal", 'never(ends_with_ignoring_case(event.from, "@example.com"))'),
    )
    running = RunningReactiveProcedure(
        source=procedure_file.read_text(), procedure_id="matcher_run"
    ).start()
    running.send(email_event("1", "Refund please"))
    running.send({**email_event("2", "RE: hello"), "from": "boss@example.com"})
    assert running.wait_until_idle()
    assert running.stop()["state"]["ran"] == ["by_name", "never_internal", "by_reference"]


@pytest.mark.parametrize(
    "when,expected_fragment",
    [
        ('event.kind == "refund"', "Lua == is evaluated eagerly"),
        ('all_of(equals("kind", "a"), event.kind ~= "b")', "Lua == is evaluated eagerly"),
        ("event.kind", "event field"),
    ],
)
def test_eager_values_fail_closed_when_the_file_loads(tmp_path, when, expected_fragment):
    procedure_file = _write(tmp_path, _rule("eager", when))
    with pytest.raises(RuntimeError, match="equals"):
        load_reactive_rules(procedure_file)
    from tactus.validation.validator import TactusValidator, ValidationMode

    validation = TactusValidator().validate(procedure_file.read_text(), ValidationMode.FULL)
    assert not validation.valid
    assert expected_fragment in validation.errors[0].message


def test_runtime_rejects_a_boolean_even_when_static_validation_cannot_see_it(tmp_path):
    procedure_file = _write(
        tmp_path,
        "local looks_innocent = (1 == 2)\n" + _rule("eager", "looks_innocent"),
    )
    with pytest.raises(RuntimeError, match="Lua == is evaluated eagerly"):
        load_reactive_rules(procedure_file)


SIDE_EFFECT_RULES = """
    local lexical_tool = Tool { description = "x", input = {}, function(args) return 1 end }
    """ + "".join(
    [
        _rule("calls_lexical_tool", "function(event) return lexical_tool({}) == 1 end"),
        _rule("calls_global_tool", "function(event) return Tool ~= nil end"),
        _rule(
            "calls_outbox",
            'function(event) Outbox.send({channel = "c", id = "i", to = "t", body = "b"}) return true end',
        ),
        _rule("calls_file", 'function(event) return File.exists("x") end'),
        _rule("calls_human", "function(event) return Human.approve({message = 'ok'}) end"),
        _rule("loops_forever", "function(event) while true do end end"),
        _rule("pure_length", "function(event) return #event.subject > 3 end"),
    ]
)


def test_plain_function_conditions_cannot_have_side_effects_or_hang(tmp_path, caplog):
    procedure_file = _write(tmp_path, SIDE_EFFECT_RULES)
    with load_reactive_rules(procedure_file) as loaded_rules:
        evaluations = {
            evaluation.rule_name: evaluation
            for evaluation in loaded_rules.evaluate_event(email_event("evt-7", "Refund please"))
        }
    assert [name for name, evaluation in evaluations.items() if evaluation.matched] == [
        "pure_length"
    ]
    failure_logs = [
        record.getMessage() for record in caplog.records if "rule_name=" in record.getMessage()
    ]
    assert len(failure_logs) == 6
    assert all("event_id=evt-7" in log_line for log_line in failure_logs)
    assert any(
        "rule_name=loops_forever" in log_line and "instruction budget" in log_line
        for log_line in failure_logs
    )
    assert any(
        "rule_name=calls_lexical_tool" in log_line and "must be pure" in log_line
        for log_line in failure_logs
    )


def test_a_failing_condition_does_not_stop_later_rules_in_the_running_loop(tmp_path):
    procedure_file = _write(
        tmp_path,
        _rule("loops_forever", "function(event) while true do end end")
        + _rule("calls_global", "function(event) return Tool ~= nil end")
        + _rule("healthy", 'equals("source", "email")'),
    )
    running = RunningReactiveProcedure(
        source=procedure_file.read_text(), procedure_id="failing_conditions"
    ).start()
    running.send(email_event("1", "hello"))
    running.send(email_event("2", "again"))
    assert running.wait_until_idle()
    assert running.stop()["state"]["ran"] == ["healthy", "healthy"]


def test_the_budget_hook_is_restored_so_later_code_is_not_throttled(tmp_path):
    procedure_file = _write(
        tmp_path, _rule("loops_forever", "function(event) while true do end end")
    )
    with load_reactive_rules(procedure_file) as loaded_rules:
        loaded_rules.evaluate_event(email_event("1", "x"))
        sandbox_hook = loaded_rules.running_procedure.session_state.event_rules[0].when
        assert sandbox_hook.run_within_budget is not None


def test_the_guard_refuses_only_inside_a_rule_condition():
    refuse_while_evaluating_rule_condition("anything")
    with evaluating_rule_condition():
        with pytest.raises(RuleConditionPurityError, match="must be pure"):
            refuse_while_evaluating_rule_condition("Tool call")
    refuse_while_evaluating_rule_condition("anything")


def test_every_primitive_with_a_side_effect_checks_the_guard():
    from tactus.primitives.file import FilePrimitive
    from tactus.primitives.handles import AgentHandle
    from tactus.primitives.human import HumanPrimitive
    from tactus.primitives.procedure import ProcedurePrimitive
    from tactus.primitives.tool_handle import ToolHandle
    from tactus.reactive.lua_binding import ReactiveLuaBinding

    attempts = [
        lambda: ToolHandle("t", lambda arguments: 1).call({}),
        lambda: AgentHandle("a")({}),
        lambda: HumanPrimitive.__new__(HumanPrimitive).approve({}),
        lambda: FilePrimitive.__new__(FilePrimitive).read("x"),
        lambda: ProcedurePrimitive.__new__(ProcedurePrimitive).run("p"),
        lambda: ProcedurePrimitive.__new__(ProcedurePrimitive).spawn("p"),
        lambda: ReactiveLuaBinding().send_outbound_message({}),
    ]
    with evaluating_rule_condition():
        for attempt in attempts:
            with pytest.raises(RuleConditionPurityError):
                attempt()
