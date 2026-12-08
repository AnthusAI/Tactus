import pytest

from tactus.core.runtime import TactusRuntime


def test_a_runtime_takes_an_operator_policy_file_or_text_not_both(tmp_path):
    with pytest.raises(ValueError):
        TactusRuntime(
            procedure_id="refunds",
            operator_policy_file=tmp_path / "operator.dw",
            operator_policy_source="permit (principal, action, resource);",
        )


def test_an_operator_policy_file_is_read_and_labelled_by_its_path(tmp_path):
    operator_policy_path = tmp_path / "operator.dw"
    operator_policy_path.write_text("permit (principal, action, resource);")
    runtime = TactusRuntime(procedure_id="refunds", operator_policy_file=operator_policy_path)

    assert runtime.operator_policy_text_and_label() == (
        "permit (principal, action, resource);",
        f"operator policy {operator_policy_path}",
    )


def test_sub_procedure_runtimes_inherit_the_operator_policy(tmp_path):
    operator_policy_path = tmp_path / "operator.dw"
    operator_policy_path.write_text("permit (principal, action, resource);")
    runtime = TactusRuntime(procedure_id="refunds", operator_policy_file=operator_policy_path)
    runtime.operator_policy_text_and_label()

    child_runtime = runtime._create_runtime_for_procedure("child", {})

    assert child_runtime.operator_policy_text_and_label() == (
        "permit (principal, action, resource);",
        f"operator policy {operator_policy_path}",
    )


def test_a_runtime_without_operator_policy_has_none():
    assert TactusRuntime(procedure_id="refunds").operator_policy_text_and_label() is None
