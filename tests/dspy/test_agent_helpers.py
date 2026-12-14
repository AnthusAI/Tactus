from types import SimpleNamespace

import dspy
import pytest

from tactus.dspy.agent import DSPyAgentHandle
from tactus.dspy.prediction import TactusPrediction
from tactus.protocols.cost import CostStats, UsageStats
from tactus.protocols.result import TactusResult


@pytest.fixture
def agent():
    return DSPyAgentHandle(name="tester")


def test_add_usage_and_cost_accumulates(agent):
    usage = UsageStats(prompt_tokens=2, completion_tokens=3, total_tokens=5)
    cost = CostStats(total_cost=0.05, prompt_cost=0.02, completion_cost=0.03, model="m")

    agent._add_usage_and_cost(usage, cost)

    assert agent.usage.total_tokens == 5
    assert agent.cost().total_cost == 0.05
    assert agent.cost().model == "m"


def test_extract_last_call_stats_empty_history(monkeypatch, agent):
    monkeypatch.setattr(dspy.settings, "lm", None)

    usage, cost = agent._extract_last_call_stats()

    assert usage.total_tokens == 0
    assert cost.total_cost == 0.0


def test_extract_last_call_stats_from_history(monkeypatch, agent):
    last_call = {
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        "model": "openai/gpt-4o",
        "cost": 0.30,
    }
    fake_lm = SimpleNamespace(history=[last_call])
    monkeypatch.setattr(dspy.settings, "lm", fake_lm)

    usage, cost = agent._extract_last_call_stats()

    assert usage.prompt_tokens == 10
    assert usage.total_tokens == 15
    assert cost.total_cost == 0.30
    assert cost.provider == "openai"


def test_module_to_strategy(agent):
    assert agent._module_to_strategy("Predict") == "predict"
    assert agent._module_to_strategy("ChainOfThought") == "chain_of_thought"
    assert agent._module_to_strategy("Raw") == "raw"

    with pytest.raises(ValueError):
        agent._module_to_strategy("Nope")


def test_prediction_to_value_json_with_a_declared_output_schema():
    agent = DSPyAgentHandle(name="tester", output_schema={"a": {"type": "number"}})
    prediction = dspy.Prediction(response='{"a": 1}')
    wrapped = TactusPrediction(prediction)

    assert agent._prediction_to_value(wrapped) == {"a": 1}


def test_a_reply_that_looks_like_json_stays_text_without_a_declared_output_schema(agent):
    prediction = dspy.Prediction(response='{"reply_body": "Hi"}')
    wrapped = TactusPrediction(prediction)

    assert agent._prediction_to_value(wrapped) == '{"reply_body": "Hi"}'


def test_prediction_to_value_multi_field(agent):
    prediction = dspy.Prediction(response="hi", extra="value")
    wrapped = TactusPrediction(prediction)

    assert agent._prediction_to_value(wrapped) == {"response": "hi", "extra": "value"}


def test_wrap_as_result(agent):
    prediction = dspy.Prediction(response="hello")
    wrapped = TactusPrediction(prediction)
    usage = UsageStats(prompt_tokens=1, completion_tokens=1, total_tokens=2)
    cost = CostStats(total_cost=0.01)

    result = agent._wrap_as_result(wrapped, usage, cost)

    assert result.output == "hello"
    assert result.usage.total_tokens == 2
    assert result.cost_stats.total_cost == 0.01


def test_should_stream_respects_log_handler():
    handler = SimpleNamespace(supports_streaming=False)
    agent = DSPyAgentHandle(name="stream", log_handler=handler)

    assert agent._should_stream() is False

    handler.supports_streaming = True
    agent.disable_streaming = True
    assert agent._should_stream() is False


def test_wrap_mock_response_records_tool_calls():
    class DummyToolPrimitive:
        def __init__(self):
            self.calls = []

        def record_call(self, tool_name, tool_args, result, agent_name=None):
            self.calls.append((tool_name, tool_args, result, agent_name))

    agent = DSPyAgentHandle(
        name="mock",
        output_schema={"field": {"type": "string"}},
        initial_message="hi",
    )
    agent._tool_primitive = DummyToolPrimitive()
    agent._turn_count = 1

    result = agent._wrap_mock_response(
        {
            "response": "done",
            "tool_calls": [{"tool": "done", "args": {"reason": "ok"}}],
            "data": {"field": "value"},
        },
        opts={},
    )

    assert result.output == "value"
    assert agent._tool_primitive.calls[0][0] == "done"


def test_get_mock_response_with_temporal_turns():
    temporal = [
        {"when_message": "first", "message": "one", "tool_calls": []},
        {"message": "two", "tool_calls": []},
    ]
    mock_config = SimpleNamespace(
        message="default",
        tool_calls=[],
        data={},
        temporal=temporal,
    )
    registry = SimpleNamespace(agent_mocks={"agent": mock_config})

    agent = DSPyAgentHandle(name="agent", registry=registry)
    agent._turn_count = 1

    result = agent._get_mock_response({"message": "first"})

    assert result.output == "one"


def test_structured_output_instructions_name_every_declared_field():
    agent = DSPyAgentHandle(
        name="analyst",
        output_schema={
            "story": {"type": "string", "required": True, "description": "Story lineage id"},
            "notes": {"type": "array"},
        },
    )

    instructions = agent._structured_output_instructions()

    assert "only a JSON object with exactly these fields" in instructions
    assert "- story (string, required): Story lineage id" in instructions
    assert "- notes (array, optional)" in instructions


def test_structured_output_instructions_read_the_serialized_agent_output_schema():
    agent = DSPyAgentHandle(
        name="analyst",
        output_schema={
            "fields": {
                "story": {
                    "name": "story",
                    "field_type": "string",
                    "required": True,
                    "description": "A story id",
                },
                "notability": {
                    "name": "notability",
                    "field_type": "number",
                    "required": True,
                    "description": None,
                },
            }
        },
    )

    instructions = agent._structured_output_instructions()

    assert "- story (string, required): A story id" in instructions
    assert "- notability (number, required)" in instructions
    assert "- fields" not in instructions


def test_validate_output_reports_missing_fields_of_a_serialized_schema():
    agent = DSPyAgentHandle(
        name="analyst",
        output_schema={
            "fields": {"story": {"name": "story", "field_type": "string", "required": True}}
        },
    )
    result = TactusResult(
        output={"storyLineage": "item-1"}, usage=UsageStats(), cost_stats=CostStats()
    )

    with pytest.raises(ValueError, match="missing required fields: story"):
        agent._validate_output(result)


def test_structured_output_instructions_absent_without_an_explicit_schema(agent):
    assert agent._structured_output_instructions() == ""


def test_prediction_to_value_accepts_json_in_a_code_fence():
    agent = DSPyAgentHandle(name="analyst", output_schema={"story": {"type": "string"}})
    prediction = TactusPrediction(dspy.Prediction(response='```json\n{"story": "item-1"}\n```'))

    assert agent._prediction_to_value(prediction) == {"story": "item-1"}


def test_cost_split_follows_the_models_per_token_prices():
    from tactus.dspy.agent import split_cost_between_prompt_and_completion

    prompt_cost, completion_cost = split_cost_between_prompt_and_completion(
        "gpt-4o-mini", 24, 7, 7.8e-06
    )

    assert prompt_cost == pytest.approx(3.6e-06, rel=0.01)
    assert completion_cost == pytest.approx(4.2e-06, rel=0.01)
    assert prompt_cost + completion_cost == pytest.approx(7.8e-06)


def test_cost_split_falls_back_to_token_share_for_an_unpriced_model():
    from tactus.dspy.agent import split_cost_between_prompt_and_completion

    prompt_cost, completion_cost = split_cost_between_prompt_and_completion(
        "no-such-model-anywhere", 30, 10, 4.0
    )

    assert prompt_cost == pytest.approx(3.0)
    assert completion_cost == pytest.approx(1.0)


def test_cost_split_is_zero_without_tokens_or_cost():
    from tactus.dspy.agent import split_cost_between_prompt_and_completion

    assert split_cost_between_prompt_and_completion("gpt-4o-mini", 0, 0, 1.0) == (0.0, 0.0)
    assert split_cost_between_prompt_and_completion("gpt-4o-mini", 5, 5, 0.0) == (0.0, 0.0)
