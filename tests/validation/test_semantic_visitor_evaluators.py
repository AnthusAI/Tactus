from tactus.validation import TactusValidator, ValidationMode

PROCEDURE_WITH_EVALUATION = """
Procedure {
    output = { greeting = field.string{required = true} },
    function(input)
        return { greeting = "Hello" }
    end
}

Evaluation({
    dataset = {
        { name = "greets", inputs = {}, expected_output = { greeting = "Hello" } }
    },
    evaluators = {
        field.equals_expected{},
        field.min_length{field = "greeting", value = 1},
        field.contains{field = "greeting", value = "Hello"}
    }
})
"""


def test_evaluator_builders_keep_their_options():
    validation_result = TactusValidator().validate(PROCEDURE_WITH_EVALUATION, ValidationMode.FULL)

    assert validation_result.registry.pydantic_evaluations["evaluators"] == [
        {"type": "equals_expected"},
        {"type": "min_length", "field": "greeting", "value": 1},
        {"type": "contains", "field": "greeting", "value": "Hello"},
    ]


def test_schema_field_builders_still_produce_field_definitions():
    validation_result = TactusValidator().validate(PROCEDURE_WITH_EVALUATION, ValidationMode.FULL)

    assert validation_result.valid
