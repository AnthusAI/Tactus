"""
A limit has to hold when a tool does its work and then raises.

These tests pin how the two count forms in docs/POLICY.md behave, and that the
operator policy shipped with the examples refuses the amounts a cap is meant to
refuse.
"""

import itertools
from pathlib import Path

import pytest

from tactus.policy.decision_point import PolicyEvent
from tactus.policy.dogwood_decision_point import DogwoodPolicyDecisionPoint
from tactus.policy.vocabulary import PolicyToolDeclaration

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]

LIMITED_TOOLS = [
    PolicyToolDeclaration("send_email", {"properties": {"to": {"type": "string"}}}),
    PolicyToolDeclaration(
        "refund",
        {
            "properties": {"order_id": {"type": "string"}, "amount": {"type": "number"}},
            "required": ["order_id"],
        },
    ),
    PolicyToolDeclaration("wire_transfer", {"properties": {}}),
]

COUNTING_POLICY = """
@id("baseline")
permit (principal, action, resource);

@id("email_limit")
forbid (principal, action == Tactus::Action::"send_email", resource)
when temporal {{
    {threshold} <= count for (t: Timepoint). where (
        formerly within 10m (Tactus::Action::"send_email"::{counted_event_kind}{{ input.to: _ }} && tp(t))
    )
}};
"""


def decision_point_for(policy_source):
    advancing_seconds = itertools.count(1_800_000_000)
    return DogwoodPolicyDecisionPoint(
        policy_source,
        LIMITED_TOOLS,
        principal_identifier="desk",
        run_identifier="run-1",
        procedure_name="desk",
        event_sink=lambda policy_log_event: None,
        whole_seconds_clock=lambda: next(advancing_seconds),
    )


def emails_allowed_out_of_eight_attempts(counted_event_kind, threshold, outcome_of_each_send):
    decision_point = decision_point_for(
        COUNTING_POLICY.format(threshold=threshold, counted_event_kind=counted_event_kind)
    )
    emails_allowed = 0
    for _ in range(8):
        email_request = PolicyEvent(
            "request", "send_email", "desk", input_arguments={"to": "ada@example.org"}
        )
        if decision_point.request(email_request).allowed:
            emails_allowed += 1
            decision_point.record_outcome(
                PolicyEvent(
                    outcome_of_each_send,
                    "send_email",
                    "desk",
                    input_arguments={"to": "ada@example.org"},
                )
            )
    return emails_allowed


def test_a_request_count_holds_a_limit_of_three_when_every_send_raises():
    assert emails_allowed_out_of_eight_attempts("request", 4, "error") == 3


def test_a_request_count_holds_a_limit_of_three_when_every_send_returns():
    assert emails_allowed_out_of_eight_attempts("request", 4, "response") == 3


def test_a_response_count_allows_exactly_the_limit_of_sends_that_return():
    assert emails_allowed_out_of_eight_attempts("response", 3, "response") == 3


def test_a_response_count_does_not_hold_sends_that_raise():
    assert emails_allowed_out_of_eight_attempts("response", 3, "error") == 8


@pytest.mark.parametrize(
    "refund_arguments, expected_to_be_allowed",
    [
        ({"order_id": "A100", "amount": 50}, True),
        ({"order_id": "A100", "amount": 100}, True),
        ({"order_id": "A100", "amount": 100.0001}, False),
        ({"order_id": "A100", "amount": 5000}, False),
        ({"order_id": "A100"}, False),
        ({"order_id": "A100", "amount": 0}, False),
        ({"order_id": "A100", "amount": -4000}, False),
    ],
)
def test_the_example_refund_cap_allows_only_a_stated_amount_inside_the_range(
    refund_arguments, expected_to_be_allowed
):
    operator_policy_source = (
        REPOSITORY_ROOT / "examples" / "policies" / "refund-limits.dw"
    ).read_text()
    decision_point = decision_point_for(operator_policy_source)
    refund_decision = decision_point.request(
        PolicyEvent("request", "refund", "desk", input_arguments=refund_arguments)
    )
    assert refund_decision.allowed is expected_to_be_allowed
