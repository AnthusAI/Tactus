import pytest

from tactus.policy.operator_policy_sources import (
    HostedOperatorPolicyError,
    hosted_operator_policy_file,
    with_hosted_operator_policy,
)


def test_no_variable_means_no_operator_policy(tmp_path):
    assert hosted_operator_policy_file({}, tmp_path) is None
    assert with_hosted_operator_policy({"a": 1}, {}) == {"a": 1}


def test_a_relative_path_resolves_against_the_lambda_task_root(tmp_path):
    (tmp_path / "operator.dw").write_text("permit (principal, action, resource);")
    environment = {"TACTUS_OPERATOR_POLICY_PATH": "operator.dw", "LAMBDA_TASK_ROOT": str(tmp_path)}
    assert with_hosted_operator_policy(None, environment) == {
        "operator_policy_file": str(tmp_path / "operator.dw")
    }


def test_a_missing_policy_file_is_an_error_rather_than_no_policy(tmp_path):
    with pytest.raises(HostedOperatorPolicyError, match="not a file"):
        hosted_operator_policy_file({"TACTUS_OPERATOR_POLICY_PATH": "gone.dw"}, tmp_path)
