from tactus.validation.validator import TactusValidator, ValidationMode

PROCEDURE_WITH_POLICY = """
Policy([[
@id("baseline")
permit (principal, action, resource);
]])

Procedure {
    function(input)
        return {}
    end
}
"""


def validate_procedure(procedure_source):
    return TactusValidator().validate(procedure_source, ValidationMode.FULL)


def test_policy_block_is_registered_by_static_validation():
    validation_result = validate_procedure(PROCEDURE_WITH_POLICY)

    assert validation_result.valid, validation_result.errors
    assert "permit (principal, action, resource);" in validation_result.registry.policy_source


def test_policy_file_reference_is_registered():
    validation_result = validate_procedure(
        PROCEDURE_WITH_POLICY.replace(
            PROCEDURE_WITH_POLICY.split("Procedure")[0], 'Policy { from = "greeter.dw" }\n'
        )
    )

    assert validation_result.valid, validation_result.errors
    assert validation_result.registry.policy_source_file_reference == "greeter.dw"


def test_policy_syntax_error_is_reported_by_static_validation():
    validation_result = validate_procedure(
        PROCEDURE_WITH_POLICY.replace("action, resource", "action resource")
    )

    assert not validation_result.valid
    assert any(
        "Policy error: line 3 of the policy" in error.message for error in validation_result.errors
    )


def test_only_one_policy_block_is_allowed():
    validation_result = validate_procedure(
        PROCEDURE_WITH_POLICY + '\nPolicy { from = "another.dw" }\n'
    )

    assert not validation_result.valid
    assert any("only one Policy block" in error.message for error in validation_result.errors)
