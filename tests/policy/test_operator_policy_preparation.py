import dogwood
import pytest

from tactus.policy.decision_point import PolicyConfigurationError, PolicyEvent
from tactus.policy.operator_policy_preparation import (
    fit_operator_policy_to_procedure,
    split_policy_into_statements,
)
from tactus.policy.runtime_installation import PolicyLayerSource, build_layer_decision_point
from tactus.policy.vocabulary import PolicyToolDeclaration, build_tool_action_schema

PROCEDURE_TOOLS = [
    PolicyToolDeclaration(
        "send_email", {"properties": {"to": {"type": "string"}, "body": {"type": "string"}}}
    ),
    PolicyToolDeclaration("done", {"properties": {"reason": {"type": "string"}}}),
]

PORTABLE_OPERATOR_POLICY = """// shared by every procedure; this comment has a ; and a "
@id("baseline")
permit (principal, action, resource);

@id("wire_cap")
forbid (principal, action == Tactus::Action::"wire_transfer", resource)
when { context.input.amount > 5 };

@id("email_needs_approval")
forbid (principal, action == Tactus::Action::"send_email", resource)
unless temporal { formerly within 1h Tactus::Action::"manager_approval"::response{} };

forbid (principal, action in [Tactus::Action::"zap", Tactus::Action::"zop"], resource)
when { context.tactus.agent == "semi;colon" };

@id("mixed")
permit (principal, action in [Tactus::Action::"zap", Tactus::Action::"done"], resource);
"""


def operator_decision_point(policy_source):
    return build_layer_decision_point(
        PolicyLayerSource(layer="operator", policy_source=policy_source, source_label="operator"),
        PROCEDURE_TOOLS,
        procedure_name="mailer",
        run_identifier="run-1",
        call_depth=0,
    )


def test_statements_split_on_semicolons_outside_strings_comments_and_brackets():
    statements = split_policy_into_statements(PORTABLE_OPERATOR_POLICY)

    assert [statement.rule_identifier for statement in statements] == [
        "baseline",
        "wire_cap",
        "email_needs_approval",
        "rule 4",
        "mixed",
    ]


def test_rules_scoped_only_to_missing_tools_are_set_aside_and_lines_are_kept():
    fitted = fit_operator_policy_to_procedure(PORTABLE_OPERATOR_POLICY, ["send_email", "done"])

    assert fitted.set_aside_rule_identifiers == ["wire_cap", "rule 4"]
    assert fitted.absent_tool_names_mentioned == ["wire_transfer", "manager_approval", "zap", "zop"]
    assert [declaration.name for declaration in fitted.absent_tool_action_declarations] == [
        "manager_approval",
        "zap",
    ]
    assert fitted.kept_rule_positions == [1, 3, 5]
    assert fitted.policy_source.count("\n") == PORTABLE_OPERATOR_POLICY.count("\n")
    assert "wire_cap" not in fitted.policy_source
    assert fitted.warning_about_absent_tools() == (
        "Operator policy names tools this procedure does not have: wire_transfer, "
        "manager_approval, zap, zop. Set aside for this run: wire_cap, rule 4."
    )
    schema = build_tool_action_schema(PROCEDURE_TOOLS + fitted.absent_tool_action_declarations)
    assert dogwood.validate(fitted.policy_source, schema)["passed"]


def test_a_missing_approval_tool_reads_as_never_approved():
    decision_point = operator_decision_point(PORTABLE_OPERATOR_POLICY)

    email = decision_point.request(
        PolicyEvent("request", "send_email", "a", input_arguments={"to": "x"})
    )
    done = decision_point.request(
        PolicyEvent("request", "done", "a", input_arguments={"reason": "r"})
    )

    assert email.deciding_rule_identifiers == ("email_needs_approval",)
    assert done.allowed


def test_a_policy_that_names_only_procedure_tools_is_unchanged():
    policy_source = '@id("baseline")\npermit (principal, action, resource);\n'

    fitted = fit_operator_policy_to_procedure(policy_source, ["send_email", "done"])

    assert fitted.policy_source == policy_source
    assert fitted.warning_about_absent_tools() == ""


def test_unnamed_rules_keep_their_position_as_written_after_a_rule_is_set_aside():
    decision_point = operator_decision_point("""
@id("wire_cap")
forbid (principal, action == Tactus::Action::"wire_transfer", resource);

permit (principal, action, resource);

forbid (principal, action == Tactus::Action::"send_email", resource);
""")

    email = decision_point.request(
        PolicyEvent("request", "send_email", "a", input_arguments={"to": "x"})
    )

    assert email.deciding_rule_identifiers == ("rule 3",)


def test_line_numbers_in_operator_errors_point_into_the_operator_file():
    with pytest.raises(PolicyConfigurationError) as raised:
        operator_decision_point("""@id("wire_cap")
forbid (principal, action == Tactus::Action::"wire_transfer", resource);

@id("bad")
forbid (principal, action == Tactus::Action::"send_email", resource)
when { context.input.to > 5 };
""")

    assert "line 6 of the policy" in str(raised.value)


def test_the_author_layer_stays_strict_about_unknown_tools():
    with pytest.raises(PolicyConfigurationError) as raised:
        build_layer_decision_point(
            PolicyLayerSource(
                layer="author",
                policy_source='forbid (principal, action == Tactus::Action::"wire_transfer", resource);',
                source_label="author",
            ),
            PROCEDURE_TOOLS,
            procedure_name="mailer",
            run_identifier="run-1",
            call_depth=0,
        )

    assert "unrecognized action" in str(raised.value)
