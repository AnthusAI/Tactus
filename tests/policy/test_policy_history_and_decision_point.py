import pytest

from tactus.policy.decision_point import ENGINE_ERROR_RULE_IDENTIFIER, PolicyDecisionPoint
from tactus.policy.builtin_allow_list_engine import BuiltinAllowListPolicyEngine
from tactus.policy.engine import PolicyDeniedError, PolicyEngine
from tactus.policy.history import (
    ACTION_OUTCOME_DENIED,
    ACTION_OUTCOME_FAILED,
    ACTION_OUTCOME_SUCCEEDED,
    FilePolicyHistoryStore,
    PolicyActionHistory,
)
from tactus.policy.policy_file import parse_policy_document
from tactus.policy.vocabulary import (
    build_egress_request_policy_request,
    build_tool_call_policy_request,
)

HISTORY_POLICY_TEXT = """
rules:
  - id: no-ping
    effect: forbid
    action: tool.call
    resource: {tool: host.ping}
history:
  counts:
    slack_posts_last_ten_minutes:
      action: egress.request
      resource: {destination: slack, method: POST}
      window_seconds: 600
    all_slack_posts:
      action: egress.request
      resource: {destination: slack, method: POST}
  once:
    secrets_read:
      action: tool.call
      resource: {tool: read_secrets}
"""


class AdjustableClock:
    def __init__(self, now_epoch_seconds=1_000.0):
        self.now_epoch_seconds = now_epoch_seconds

    def __call__(self):
        return self.now_epoch_seconds


def slack_post_request():
    return build_egress_request_policy_request(
        destination_name="slack", host="slack.com", method="POST", path="/api/chat.postMessage"
    )


def test_only_successful_actions_count_and_windows_expire():
    declarations = parse_policy_document(HISTORY_POLICY_TEXT).history_queries
    clock = AdjustableClock()
    history = PolicyActionHistory(clock=clock)
    for request_number, outcome in enumerate(
        [ACTION_OUTCOME_SUCCEEDED, ACTION_OUTCOME_FAILED, ACTION_OUTCOME_DENIED]
    ):
        history.record_action_outcome(
            broker_request_identifier=f"request-{request_number}",
            action_kind=slack_post_request().action_kind,
            resource=slack_post_request().resource,
            outcome=outcome,
        )
    facts = history.compute_history_facts(declarations)
    assert facts == {
        "slack_posts_last_ten_minutes": 1,
        "all_slack_posts": 1,
        "secrets_read": False,
    }
    clock.now_epoch_seconds += 601
    facts_after_window = history.compute_history_facts(declarations)
    assert facts_after_window["slack_posts_last_ten_minutes"] == 0
    assert facts_after_window["all_slack_posts"] == 1


def test_recording_the_same_request_twice_counts_once():
    history = PolicyActionHistory()
    for _ in range(2):
        history.record_action_outcome(
            broker_request_identifier="same",
            action_kind=slack_post_request().action_kind,
            resource=slack_post_request().resource,
            outcome=ACTION_OUTCOME_SUCCEEDED,
        )
    assert len(history.entries) == 1


def test_history_round_trips_through_the_file_store(tmp_path):
    store = FilePolicyHistoryStore(tmp_path)
    history = PolicyActionHistory()
    history.record_action_outcome(
        broker_request_identifier="a",
        action_kind=slack_post_request().action_kind,
        resource=slack_post_request().resource,
        outcome=ACTION_OUTCOME_SUCCEEDED,
    )
    store.save("run/with:odd chars", history)
    reloaded_history = store.load("run/with:odd chars")
    assert reloaded_history.entries == history.entries
    assert store.history_file_path("run/with:odd chars").parent == tmp_path


def test_decision_point_emits_events_and_raises_typed_denial():
    recorded_events = []
    decision_point = PolicyDecisionPoint(
        BuiltinAllowListPolicyEngine(parse_policy_document(HISTORY_POLICY_TEXT)),
        event_handler=recorded_events.append,
        run_identifier="run-1",
        procedure_identifier="procedure",
    )
    decision_point.authorize(
        build_tool_call_policy_request(tool_name="host.echo"), broker_request_identifier="r1"
    )
    with pytest.raises(PolicyDeniedError) as raised:
        decision_point.authorize(
            build_tool_call_policy_request(tool_name="host.ping"), broker_request_identifier="r2"
        )
    assert raised.value.to_error_payload()["rule_id"] == "no-ping"
    assert [event["decision"] for event in recorded_events] == ["permit", "deny"]
    assert recorded_events[0]["run_id"] == "run-1"
    assert recorded_events[0]["procedure_id"] == "procedure"
    assert recorded_events[1]["rule_id"] == "no-ping"


def test_engine_failure_denies():
    class BrokenEngine(PolicyEngine):
        engine_name = "broken"

        def decide(self, policy_request):
            raise RuntimeError("boom")

    with pytest.raises(PolicyDeniedError) as raised:
        PolicyDecisionPoint(BrokenEngine()).authorize(
            build_tool_call_policy_request(tool_name="host.echo")
        )
    assert raised.value.policy_decision.rule_identifier == ENGINE_ERROR_RULE_IDENTIFIER


def test_history_is_persisted_and_reloaded_only_when_facts_are_declared(tmp_path):
    store = FilePolicyHistoryStore(tmp_path)
    engine = BuiltinAllowListPolicyEngine(parse_policy_document(HISTORY_POLICY_TEXT))
    first_decision_point = PolicyDecisionPoint(engine, run_identifier="run-7", history_store=store)
    first_decision_point.authorize(slack_post_request(), broker_request_identifier="post-1")
    first_decision_point.record_action_outcome(
        slack_post_request(), broker_request_identifier="post-1", succeeded=True
    )
    resumed_decision_point = PolicyDecisionPoint(
        engine, run_identifier="run-7", history_store=store
    )
    assert len(resumed_decision_point.history.entries) == 1

    engine_without_history = BuiltinAllowListPolicyEngine()
    PolicyDecisionPoint(
        engine_without_history, run_identifier="run-8", history_store=store
    ).record_action_outcome(slack_post_request(), broker_request_identifier="x", succeeded=True)
    assert not store.history_file_path("run-8").exists()
