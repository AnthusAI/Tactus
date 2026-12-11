"""
Sending a decision request to a provider over HTTPS.

A response the provider rejects is raised to procedure code at once. A request
that never got an answer, because the connection failed or timed out, is tried
again twice.
"""

from __future__ import annotations

import os
from typing import Any, Callable

import httpx

from tactus.decisions.providers import (
    DecisionProviderAdapter,
    DecisionProviderError,
    ProviderHttpRequest,
)

ATTEMPTS_FOR_A_REQUEST_THAT_GOT_NO_ANSWER = 3
LONGEST_PROVIDER_ERROR_DETAIL_SHOWN = 500

ProviderRequestSender = Callable[[DecisionProviderAdapter, ProviderHttpRequest, float], Any]


def api_key_for(provider_adapter: DecisionProviderAdapter, decision_name: str) -> str:
    api_key = os.environ.get(provider_adapter.api_key_environment_variable)
    if not api_key:
        raise DecisionProviderError(
            f"Decision '{decision_name}' uses provider '{provider_adapter.provider_name}', "
            f"which needs {provider_adapter.api_key_environment_variable}. Set it in the "
            "environment or in a .env file next to the procedure."
        )
    return api_key


def send_provider_request_over_https(
    provider_adapter: DecisionProviderAdapter,
    http_request: ProviderHttpRequest,
    timeout_seconds: float,
    *,
    decision_name: str = "",
    http_client_factory: Callable[..., Any] = httpx.Client,
) -> Any:
    request_headers = {
        "Authorization": f"Bearer {api_key_for(provider_adapter, decision_name)}",
        "Content-Type": "application/json",
        **http_request.headers_besides_authorization,
    }
    last_transport_failure: Exception | None = None
    for _attempt_number in range(ATTEMPTS_FOR_A_REQUEST_THAT_GOT_NO_ANSWER):
        try:
            with http_client_factory(timeout=timeout_seconds) as http_client:
                http_response = http_client.post(
                    http_request.url, json=dict(http_request.json_body), headers=request_headers
                )
        except httpx.TransportError as transport_failure:
            last_transport_failure = transport_failure
            continue
        if http_response.status_code >= 400:
            raise DecisionProviderError(
                f"{provider_adapter.provider_name} rejected the decision request with HTTP "
                f"{http_response.status_code}: "
                f"{http_response.text[:LONGEST_PROVIDER_ERROR_DETAIL_SHOWN]}"
            )
        return http_response.json()
    raise DecisionProviderError(
        f"{provider_adapter.provider_name} could not be reached after "
        f"{ATTEMPTS_FOR_A_REQUEST_THAT_GOT_NO_ANSWER} attempts: {last_transport_failure}"
    ) from last_transport_failure
