import pytest

from tactus.policy.builtin_allow_list_engine import (
    DEFAULT_DENY_RULE_IDENTIFIER,
    DEFAULT_PERMIT_RULE_IDENTIFIER,
    HOST_TOOL_ALLOW_LIST_RULE_IDENTIFIER,
    BuiltinAllowListPolicyEngine,
)
from tactus.policy.engine import PolicyConfigurationError, PolicyEngineUnavailableError
from tactus.policy.engine_registry import build_policy_engine
from tactus.policy.policy_file import load_policy_document_from_path, parse_policy_document
from tactus.policy.vocabulary import (
    build_egress_request_policy_request,
    build_llm_chat_policy_request,
    build_mcp_call_tool_policy_request,
    build_tool_call_policy_request,
)


def test_empty_policy_document_is_builtin_with_default_permit():
    policy_document = parse_policy_document("")
    assert policy_document.engine_name == "builtin"
    assert policy_document.default_effect == "permit"
    assert policy_document.builtin_rules == ()


def test_builtin_engine_without_policy_enforces_host_tool_allow_list_only():
    engine = BuiltinAllowListPolicyEngine(registered_host_tool_names={"host.echo"})
    assert engine.decide(build_tool_call_policy_request(tool_name="host.echo")).permitted
    refused_decision = engine.decide(build_tool_call_policy_request(tool_name="host.rm"))
    assert not refused_decision.permitted
    assert refused_decision.rule_identifier == HOST_TOOL_ALLOW_LIST_RULE_IDENTIFIER
    model_decision = engine.decide(
        build_llm_chat_policy_request(provider_name="openai", model_name="gpt-4o")
    )
    assert model_decision.permitted
    assert model_decision.rule_identifier == DEFAULT_PERMIT_RULE_IDENTIFIER


def test_forbid_wins_over_permit_regardless_of_order():
    policy_document = parse_policy_document("""
rules:
  - id: allow-filesystem
    effect: permit
    action: mcp.call_tool
    resource: {server: filesystem}
  - id: no-writes
    effect: forbid
    description: read only
    action: mcp.call_tool
    resource: {server: filesystem, tool: "write_*"}
""")
    engine = BuiltinAllowListPolicyEngine(policy_document)
    write_decision = engine.decide(
        build_mcp_call_tool_policy_request(server_name="filesystem", tool_name="write_file")
    )
    assert (write_decision.permitted, write_decision.rule_identifier) == (False, "no-writes")
    assert write_decision.rule_description == "read only"
    read_decision = engine.decide(
        build_mcp_call_tool_policy_request(server_name="filesystem", tool_name="read_file")
    )
    assert (read_decision.permitted, read_decision.rule_identifier) == (True, "allow-filesystem")


def test_default_deny_applies_when_nothing_matches():
    engine = BuiltinAllowListPolicyEngine(parse_policy_document("default: deny"))
    decision = engine.decide(build_llm_chat_policy_request(provider_name="openai", model_name="x"))
    assert (decision.permitted, decision.rule_identifier) == (False, DEFAULT_DENY_RULE_IDENTIFIER)


def test_egress_method_matching_is_case_insensitive_and_paths_glob():
    engine = BuiltinAllowListPolicyEngine(parse_policy_document("""
rules:
  - id: no-posts-to-slack
    effect: forbid
    action: egress.request
    resource: {destination: slack, method: post, path: "/api/*"}
"""))
    post_request = build_egress_request_policy_request(
        destination_name="slack", host="slack.com", method="POST", path="/api/chat.postMessage"
    )
    get_request = build_egress_request_policy_request(
        destination_name="slack", host="slack.com", method="GET", path="/api/users"
    )
    assert not engine.decide(post_request).permitted
    assert engine.decide(get_request).permitted


@pytest.mark.parametrize(
    ("policy_text", "expected_message_fragment"),
    [
        ("rules: [", "could not be parsed"),
        ("rules:\n  - id: a\n    effect: allow\n", "effect must be one of"),
        ("rules:\n  - effect: forbid\n", "non-empty id"),
        ("rules:\n  - {id: a, effect: forbid}\n  - {id: a, effect: forbid}\n", "duplicate rule id"),
        ("rules:\n  - {id: a, effect: forbid, action: shell.exec}\n", "Valid actions"),
        (
            "rules:\n  - {id: a, effect: forbid, action: tool.call, resource: {model: x}}\n",
            "unknown resource attribute",
        ),
        ("rulez: []\n", "unknown policy fields"),
        ("default: maybe\n", "default must be one of"),
        ("version: 7\n", "unsupported policy version"),
        ("engine: cedar\nrules:\n  - {id: a, effect: forbid}\n", "only to the builtin engine"),
        (
            "history:\n  counts:\n    posts: {action: egress.request, window_seconds: -1}\n",
            "window_seconds must be a positive number",
        ),
        ("history:\n  counts:\n    not-an-identifier: {}\n", "must be identifiers"),
    ],
)
def test_invalid_policies_fail_with_location(policy_text, expected_message_fragment):
    with pytest.raises(PolicyConfigurationError) as raised:
        parse_policy_document(policy_text, source_name="policy.yaml")
    assert expected_message_fragment in str(raised.value)
    assert "policy.yaml" in str(raised.value)


def test_rule_errors_point_at_the_rule_line(tmp_path):
    policy_file_path = tmp_path / "policy.yaml"
    policy_file_path.write_text(
        "default: permit\nrules:\n  - id: ok\n    effect: forbid\n  - id: bad\n    effect: nope\n"
    )
    with pytest.raises(PolicyConfigurationError) as raised:
        load_policy_document_from_path(policy_file_path)
    assert f"{policy_file_path}:5" in str(raised.value)


def test_missing_policy_file_is_a_configuration_error(tmp_path):
    with pytest.raises(PolicyConfigurationError) as raised:
        load_policy_document_from_path(tmp_path / "absent.yaml")
    assert "could not be read" in str(raised.value)


def test_unknown_engine_names_the_problem():
    with pytest.raises(PolicyEngineUnavailableError) as raised:
        build_policy_engine(parse_policy_document("engine: opa"))
    assert "'opa' is not installed" in str(raised.value)


def test_cedar_engine_without_extra_names_the_extra(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def import_without_cedarpy(name, *arguments, **keyword_arguments):
        if name == "cedarpy":
            raise ImportError("No module named 'cedarpy'")
        return real_import(name, *arguments, **keyword_arguments)

    monkeypatch.setattr(builtins, "__import__", import_without_cedarpy)
    with pytest.raises(PolicyEngineUnavailableError) as raised:
        build_policy_engine(parse_policy_document("engine: cedar\ncedar: {policies: 'x'}\n"))
    assert "tactus[cedar]" in str(raised.value)
