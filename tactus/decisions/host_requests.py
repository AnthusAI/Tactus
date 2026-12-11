"""
Decision requests from inside the Docker sandbox.

The container holds no provider key. A decision asked there is handed to the
broker on the host, which adds the key and sends the request. The host only
ever sends to a known provider's own address, so the broker cannot be used to
reach anything else with the operator's key.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any, Mapping

from tactus.decisions.providers import (
    DECISION_PROVIDER_ADAPTERS,
    DecisionProviderAdapter,
    DecisionProviderError,
    ProviderHttpRequest,
)
from tactus.decisions.provider_requests import send_provider_request_over_https

BROKER_DECISION_REQUEST_METHOD = "decision.request"
LONGEST_TIMEOUT_THE_HOST_ACCEPTS_SECONDS = 300.0


def answer_decision_request_on_the_host(request_parameters: Any) -> dict[str, Any]:
    if not isinstance(request_parameters, Mapping):
        return {"ok": False, "error": "params must be an object"}
    provider_adapter = DECISION_PROVIDER_ADAPTERS.get(str(request_parameters.get("provider")))
    if provider_adapter is None:
        return {
            "ok": False,
            "error": f"{request_parameters.get('provider')!r} is not a decision provider",
        }
    json_body = request_parameters.get("json_body")
    if not isinstance(json_body, Mapping):
        return {"ok": False, "error": "params.json_body must be an object"}
    requested_headers = request_parameters.get("headers_besides_authorization") or {}
    if not isinstance(requested_headers, Mapping):
        return {"ok": False, "error": "params.headers_besides_authorization must be an object"}
    try:
        timeout_seconds = min(
            float(request_parameters.get("timeout_seconds") or 30.0),
            LONGEST_TIMEOUT_THE_HOST_ACCEPTS_SECONDS,
        )
        response_body = send_provider_request_over_https(
            provider_adapter,
            ProviderHttpRequest(
                url=provider_adapter.request_url,
                json_body=dict(json_body),
                headers_besides_authorization={
                    header_name: str(header_value)
                    for header_name, header_value in requested_headers.items()
                    if header_name in provider_adapter.header_names_the_adapter_may_send
                },
            ),
            timeout_seconds,
            decision_name=str(request_parameters.get("decision_name") or ""),
        )
    except DecisionProviderError as provider_error:
        return {"ok": False, "error": str(provider_error)}
    except Exception as unexpected_error:
        return {"ok": False, "error": f"the decision request failed: {unexpected_error}"}
    return {"ok": True, "body": response_body}


def send_provider_request_through_the_broker(
    broker_client: Any,
    provider_adapter: DecisionProviderAdapter,
    http_request: ProviderHttpRequest,
    timeout_seconds: float,
    *,
    decision_name: str = "",
) -> Any:
    answers: list[Mapping[str, Any]] = []
    failures: list[BaseException] = []

    def ask_the_host() -> None:
        try:
            answers.append(
                asyncio.run(
                    broker_client.decision_request(
                        {
                            "provider": provider_adapter.provider_name,
                            "decision_name": decision_name,
                            "json_body": dict(http_request.json_body),
                            "headers_besides_authorization": dict(
                                http_request.headers_besides_authorization
                            ),
                            "timeout_seconds": timeout_seconds,
                        }
                    )
                )
            )
        except BaseException as failure:
            failures.append(failure)

    asking_thread = threading.Thread(target=ask_the_host, daemon=True)
    asking_thread.start()
    asking_thread.join()
    if failures:
        raise DecisionProviderError(
            f"the host could not be reached for decision '{decision_name}': {failures[0]}"
        ) from failures[0]
    host_answer = answers[0]
    if not host_answer.get("ok"):
        raise DecisionProviderError(str(host_answer.get("error") or "the host gave no answer"))
    return host_answer.get("body")
