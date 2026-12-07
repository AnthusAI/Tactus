import pytest

from tactus.policy.cedar_engine import (
    CEDAR_DEFAULT_DENY_RULE_IDENTIFIER,
    generate_cedar_schema_text,
)
from tactus.policy.engine import PolicyConfigurationError
from tactus.policy.engine_registry import build_policy_engine
from tactus.policy.policy_file import parse_policy_document
from tactus.policy.vocabulary import (
    build_llm_chat_policy_request,
    build_tool_call_policy_request,
)

pytest.importorskip("cedarpy")


def cedar_engine_for(cedar_policies, history_section="", **engine_options):
    indented_cedar_policies = "\n".join(f"    {line}" for line in cedar_policies.splitlines())
    policy_text = (
        f"engine: cedar\n{history_section}cedar:\n  policies: |\n{indented_cedar_policies}\n"
    )
    return build_policy_engine(parse_policy_document(policy_text), **engine_options)


def test_schema_includes_declared_history_facts():
    policy_document = parse_policy_document("""
history:
  counts:
    posts: {action: egress.request}
  once:
    secrets_read: {action: tool.call}
""")
    schema_text = generate_cedar_schema_text(policy_document.history_queries)
    assert "history: {posts: Long, secrets_read: Bool}" in schema_text
    assert 'action "egress.request" appliesTo' in schema_text


def test_cedar_denies_what_no_permit_allows():
    engine = cedar_engine_for('permit(principal, action == Action::"tool.call", resource);')
    model_decision = engine.decide(
        build_llm_chat_policy_request(provider_name="openai", model_name="gpt-4o")
    )
    assert not model_decision.permitted
    assert model_decision.rule_identifier == CEDAR_DEFAULT_DENY_RULE_IDENTIFIER


def test_cedar_conditions_can_read_argument_names_and_resource_attributes():
    engine = cedar_engine_for(
        "permit(principal, action, resource);\n"
        '@id("no-path-argument")\n'
        'forbid(principal, action == Action::"tool.call", resource)\n'
        '  when { resource.tool like "fs.*" && context.argument_names.contains("path") };'
    )
    assert engine.decide(build_tool_call_policy_request(tool_name="fs.list")).permitted
    denied_decision = engine.decide(
        build_tool_call_policy_request(tool_name="fs.read", tool_arguments={"path": "/etc"})
    )
    assert denied_decision.rule_identifier == "no-path-argument"


def test_host_tool_allow_list_still_applies_under_cedar():
    engine = cedar_engine_for(
        "permit(principal, action, resource);", registered_host_tool_names={"host.echo"}
    )
    assert not engine.decide(build_tool_call_policy_request(tool_name="host.rm")).permitted


def test_unparseable_cedar_is_a_configuration_error():
    with pytest.raises(PolicyConfigurationError) as raised:
        cedar_engine_for("permit(principal,")
    assert "could not be parsed" in str(raised.value)


def test_cedar_policy_file_is_resolved_next_to_the_policy_file(tmp_path):
    (tmp_path / "rules.cedar").write_text('@id("all")\npermit(principal, action, resource);\n')
    policy_file_path = tmp_path / "policy.yaml"
    policy_file_path.write_text("engine: cedar\ncedar:\n  policy_file: rules.cedar\n")
    from tactus.policy.policy_file import load_policy_document_from_path

    engine = build_policy_engine(load_policy_document_from_path(policy_file_path))
    decision = engine.decide(build_tool_call_policy_request(tool_name="anything"))
    assert (decision.permitted, decision.rule_identifier) == (True, "all")
