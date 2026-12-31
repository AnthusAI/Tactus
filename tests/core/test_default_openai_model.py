"""Every OpenAI default model is GPT-6 Luna; explicit choices are kept."""

from tactus.core.registry import AgentDeclaration
from tactus.protocols.config import TactusConfig
from tactus.providers.openai import OpenAIProvider


def test_agent_declaration_defaults_to_gpt_6_luna():
    assert AgentDeclaration(name="worker", system_prompt="Work").model == "gpt-6-luna"


def test_agent_declaration_keeps_explicit_model():
    declaration = AgentDeclaration(name="worker", system_prompt="Work", model="gpt-4o-mini")
    assert declaration.model == "gpt-4o-mini"


def test_config_default_model_is_gpt_6_luna():
    assert TactusConfig.model_fields["default_model"].default == "gpt-6-luna"


def test_openai_provider_knows_gpt_6_luna():
    assert "gpt-6-luna" in OpenAIProvider.KNOWN_MODELS
    assert OpenAIProvider.validate_model("gpt-6-luna")
