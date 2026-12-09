import json

import pytest

pytest.importorskip("aws_durable_execution_sdk_python")
pytest.importorskip("aws_durable_execution_sdk_python_testing")

from tactus.adapters.aws_durable import (
    AWS_DURABLE_STEP_PAYLOAD_LIMIT_BYTES,
    DurableResultNotSerializableError,
)
from tactus.adapters.aws_durable.result_codec import (
    decode_checkpoint_result,
    encode_checkpoint_result,
)
from tactus.protocols.result import TactusResult

from tests.adapters.aws_durable.support import (
    build_handler,
    run_to_completion,
)

PROCEDURE_RETURNING_LARGE_STEP_RESULT = """
Procedure {
    input = { size = field.number{required = true} },
    output = { length = field.number{required = true} },
    function(input)
        local small = Step.checkpoint(function() return "small" end)
        local big = Step.checkpoint(function() return string.rep("x", input.size) end)
        return { length = #big }
    end
}
"""


def test_a_step_result_over_the_one_megabyte_limit_fails_naming_the_step_and_size():
    handler = build_handler(PROCEDURE_RETURNING_LARGE_STEP_RESULT)

    result = run_to_completion(handler, {"size": AWS_DURABLE_STEP_PAYLOAD_LIMIT_BYTES + 10})

    assert result.status.value == "FAILED"
    message = result.error.message
    assert "00001_explicit_checkpoint" in message
    assert "1,048,588-byte result" in message
    assert "1,048,576-byte limit" in message
    assert "summary" in message
    assert [operation.status.value for operation in result.operations][0] == "SUCCEEDED"
    assert result.operations[-1].name == "00001_explicit_checkpoint"
    assert result.operations[-1].status.value != "SUCCEEDED"


def test_a_step_result_under_the_limit_succeeds():
    handler = build_handler(PROCEDURE_RETURNING_LARGE_STEP_RESULT)

    result = run_to_completion(handler, {"size": 200_000})

    assert result.status.value == "SUCCEEDED", result.error
    assert json.loads(result.result) == {"length": 200_000}


def test_the_payload_limit_is_configurable():
    handler = build_handler(PROCEDURE_RETURNING_LARGE_STEP_RESULT, payload_limit_bytes=500)

    result = run_to_completion(handler, {"size": 1000})

    assert result.status.value == "FAILED"
    assert "500-byte limit" in result.error.message


def test_tactus_results_round_trip_through_the_saved_json_form():
    original = TactusResult(output="hello")

    encoded = encode_checkpoint_result(original, "00000_agent_turn", "agent_turn")
    restored = decode_checkpoint_result(json.loads(json.dumps(encoded)))

    assert isinstance(restored, TactusResult)
    assert restored.output == "hello"


def test_plain_nested_values_round_trip_unchanged():
    value = {"items": [1, 2.5, "three", None, True], "nested": {"key": "value"}}

    encoded = encode_checkpoint_result(value, "00000_explicit_checkpoint", "explicit_checkpoint")

    assert decode_checkpoint_result(json.loads(json.dumps(encoded))) == value


def test_an_unserializable_value_is_reported_with_the_step_name():
    with pytest.raises(DurableResultNotSerializableError) as raised:
        encode_checkpoint_result(object(), "00003_explicit_checkpoint", "explicit_checkpoint")

    assert "00003_explicit_checkpoint" in str(raised.value)
    assert "object" in str(raised.value)
