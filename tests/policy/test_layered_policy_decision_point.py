import pytest

from tactus.policy.decision_point import PolicyDecision, PolicyEvent, RecordedPolicyEvent
from tactus.policy.dogwood_decision_point import DogwoodPolicyDecisionPoint
from tactus.policy.layered_decision_point import LayeredPolicyDecisionPoint
from tactus.policy.runtime_installation import PolicyLayerSource, build_layer_decision_point
from tactus.policy.vocabulary import PolicyToolDeclaration
from tactus.protocols.models import PolicyDecisionEvent, PolicyHistoryEvent

AUTHOR_POLICY = """
@id("baseline")
permit (principal, action, resource);

@id("one_refund_per_order")
forbid (principal, action == Tactus::Action::"refund", resource)
when temporal {
    formerly within 24h Tactus::Action::"refund"::response{ input.order_id: context.input.order_id }
};

@id("no_email")
forbid (principal, action == Tactus::Action::"send_email", resource);
"""

OPERATOR_DENY_LIST_POLICY = """
@id("baseline")
permit (principal, action, resource);

@id("refund_cap")
forbid (principal, action == Tactus::Action::"refund", resource)
when { context.input.amount.greaterThan(decimal("100.0")) };

@id("no_refunds_after_an_email_attempt")
forbid (principal, action == Tactus::Action::"refund", resource)
when temporal { formerly within 1h Tactus::Action::"send_email"::request{} };
"""

OPERATOR_ALLOW_LIST_POLICY = """
@id("allow_done")
permit (principal, action == Tactus::Action::"done", resource);

@id("small_refunds_only")
permit (principal, action == Tactus::Action::"refund", resource)
when { context.input.amount.lessThanOrEqual(decimal("100.0")) };
"""

SUPPORT_TOOLS = [
    PolicyToolDeclaration(
        "refund",
        {
            "properties": {"order_id": {"type": "string"}, "amount": {"type": "number"}},
            "required": ["order_id", "amount"],
        },
    ),
    PolicyToolDeclaration(
        "send_email", {"properties": {"to": {"type": "string"}, "body": {"type": "string"}}}
    ),
    PolicyToolDeclaration("done", {"properties": {"reason": {"type": "string"}}}),
]


def layer_decision_point(policy_source, layer):
    return build_layer_decision_point(
        PolicyLayerSource(layer=layer, policy_source=policy_source, source_label=layer),
        SUPPORT_TOOLS,
        procedure_name="support",
        run_identifier="run-1",
        call_depth=0,
    )


def build_layered(operator_policy=OPERATOR_DENY_LIST_POLICY, author_policy=AUTHOR_POLICY):
    recorded_log_events = []
    layers = []
    if operator_policy is not None:
        layers.append(("operator", layer_decision_point(operator_policy, "operator")))
    if author_policy is not None:
        layers.append(("author", layer_decision_point(author_policy, "author")))
    return (
        LayeredPolicyDecisionPoint(layers, event_sink=recorded_log_events.append),
        recorded_log_events,
    )


def refund_request(order_id, amount):
    return PolicyEvent(
        "request", "refund", "support", input_arguments={"order_id": order_id, "amount": amount}
    )


def refund_response(order_id, amount):
    return PolicyEvent(
        "response", "refund", "support", input_arguments={"order_id": order_id, "amount": amount}
    )


def ask_and_record_if_allowed(decision_point, order_id, amount):
    decision = decision_point.request(refund_request(order_id, amount))
    if decision.allowed:
        decision_point.record_outcome(refund_response(order_id, amount))
    return decision


def test_the_documented_table_of_combined_outcomes():
    decision_point, _ = build_layered()

    decisions = [
        ask_and_record_if_allowed(decision_point, "A100", 5000),
        ask_and_record_if_allowed(decision_point, "A100", 50),
        ask_and_record_if_allowed(decision_point, "A100", 50),
        ask_and_record_if_allowed(decision_point, "A100", 5000),
    ]

    assert [decision.verdict for decision in decisions] == ["deny", "allow", "deny", "deny"]
    assert [decision.denial_message() for decision in decisions if not decision.allowed] == [
        "Denied by policy (operator: refund_cap)",
        "Denied by policy (author: one_refund_per_order)",
        "Denied by policy (operator: refund_cap; author: one_refund_per_order)",
    ]
    first_refund_layers = {
        layer_decision.layer: (layer_decision.verdict, layer_decision.deciding_rule_identifiers)
        for layer_decision in decisions[0].layer_decisions
    }
    assert first_refund_layers == {
        "operator": ("deny", ("refund_cap",)),
        "author": ("allow", ("baseline",)),
    }


def test_an_author_permit_cannot_widen_an_operator_allow_list():
    decision_point, _ = build_layered(operator_policy=OPERATOR_ALLOW_LIST_POLICY)

    large_refund = decision_point.request(refund_request("A100", 5000))
    small_refund = decision_point.request(refund_request("B200", 50))

    assert large_refund.denial_message() == (
        'Denied by policy (operator: no rule permits Tactus::Action::"refund")'
    )
    assert small_refund.allowed


def test_merging_the_layers_into_one_policy_would_have_allowed_the_large_refund():
    merged_decision_point = DogwoodPolicyDecisionPoint(
        AUTHOR_POLICY + "\n" + OPERATOR_ALLOW_LIST_POLICY,
        SUPPORT_TOOLS,
        principal_identifier="support",
        run_identifier="run-1",
        procedure_name="support",
    )

    assert merged_decision_point.request(refund_request("A100", 5000)).allowed


def test_every_layer_sees_requests_that_another_layer_denied():
    decision_point, _ = build_layered()

    email = decision_point.request(
        PolicyEvent("request", "send_email", "support", input_arguments={"to": "a", "body": "b"})
    )
    refund = decision_point.request(refund_request("B200", 20))

    assert email.denial_message() == "Denied by policy (author: no_email)"
    assert (
        refund.denial_message() == "Denied by policy (operator: no_refunds_after_an_email_attempt)"
    )


def test_one_combined_event_is_emitted_with_each_layers_verdict():
    decision_point, recorded_log_events = build_layered()

    decision_point.request(refund_request("A100", 5000))
    decision_point.record_outcome(refund_response("A100", 50))

    decision_events = [
        event for event in recorded_log_events if isinstance(event, PolicyDecisionEvent)
    ]
    history_events = [
        event for event in recorded_log_events if isinstance(event, PolicyHistoryEvent)
    ]
    assert len(decision_events) == 1
    assert decision_events[0].verdict == "deny"
    assert decision_events[0].layer == "operator"
    assert decision_events[0].deciding_rules == ["refund_cap"]
    assert decision_events[0].message == "Policy deny refund (operator: refund_cap)"
    assert [
        (layer.layer, layer.verdict, layer.deciding_rules)
        for layer in decision_events[0].layer_decisions
    ] == [("operator", "deny", ["refund_cap"]), ("author", "allow", ["baseline"])]
    assert len(history_events) == 1


def test_a_single_author_layer_reads_exactly_as_before():
    decision_point, _ = build_layered(operator_policy=None)

    email = decision_point.request(
        PolicyEvent("request", "send_email", "support", input_arguments={"to": "a", "body": "b"})
    )

    assert email.denial_message() == "Denied by policy (author: no_email)"
    assert email.layer == "author"
    assert [layer_decision.layer for layer_decision in email.layer_decisions] == ["author"]


class RaisingDecisionPoint:
    def governs_action(self, action_group, action_name):
        return True

    def request(self, policy_event):
        raise RuntimeError("engine exploded")

    def record_outcome(self, policy_event):
        raise RuntimeError("engine exploded")

    def restore(self, recorded_events):
        return []


def test_a_layer_that_raises_denies_and_the_others_still_record():
    author_decision_point = layer_decision_point(AUTHOR_POLICY, "author")
    decision_point = LayeredPolicyDecisionPoint(
        [("operator", RaisingDecisionPoint()), ("author", author_decision_point)]
    )

    decision = decision_point.request(refund_request("A100", 50))
    decision_point.record_outcome(refund_response("A100", 50))

    assert decision.denial_message() == (
        "Denied by policy (operator: the policy engine could not reach a decision)"
    )
    assert not author_decision_point.request(refund_request("A100", 50)).allowed


def test_restore_compares_each_layer_with_its_own_recorded_verdict():
    decision_point, _ = build_layered()
    recorded_events = [
        RecordedPolicyEvent(
            refund_request("A100", 5000),
            1_799_999_990,
            "deny",
            {"operator": "deny", "author": "allow"},
        ),
        RecordedPolicyEvent(
            refund_request("A100", 50),
            1_799_999_991,
            "allow",
            {"operator": "allow", "author": "deny"},
        ),
    ]

    assert decision_point.restore(recorded_events) == [
        "author: refund was recorded as deny but the policy now says allow"
    ]


def test_a_layered_decision_point_needs_a_layer():
    with pytest.raises(ValueError):
        LayeredPolicyDecisionPoint([])


def test_a_plain_decision_reports_itself_as_its_layer():
    decision = PolicyDecision(allowed=False, action_name="refund", reason="nope")

    assert decision.decision_for_layer("author") is decision
    assert decision.decision_for_layer("operator") is None
