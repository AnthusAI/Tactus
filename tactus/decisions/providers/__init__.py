"""
Provider adapters: each translates the one neutral decision request into a
provider's own request and translates the response back.

Adding a provider means adding an adapter here. Nothing in the language or in
the answers procedure code reads depends on which adapter ran.
"""

from __future__ import annotations

from tactus.decisions.providers.adapter import (
    DecisionProviderAdapter,
    DecisionProviderError,
    ProviderHttpRequest,
    ProviderResponse,
)
from tactus.decisions.providers.openai_adapter import OpenAIDecisionsAdapter
from tactus.decisions.providers.typesafe_adapter import TypesafeSystemOneAdapter

DECISION_PROVIDER_ADAPTERS: dict[str, DecisionProviderAdapter] = {
    adapter.provider_name: adapter
    for adapter in (TypesafeSystemOneAdapter(), OpenAIDecisionsAdapter())
}


def decision_provider_adapter_named(provider_name: str) -> DecisionProviderAdapter:
    adapter = DECISION_PROVIDER_ADAPTERS.get(provider_name)
    if adapter is None:
        known_provider_names = ", ".join(sorted(DECISION_PROVIDER_ADAPTERS))
        raise DecisionProviderError(
            f"'{provider_name}' is not a decision provider; use one of {known_provider_names}"
        )
    return adapter


__all__ = [
    "DECISION_PROVIDER_ADAPTERS",
    "DecisionProviderAdapter",
    "DecisionProviderError",
    "ProviderHttpRequest",
    "ProviderResponse",
    "decision_provider_adapter_named",
]
