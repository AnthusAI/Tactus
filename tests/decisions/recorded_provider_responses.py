"""
Provider responses recorded from real calls on 2026-12-11 (jev-1.14.0 and
gpt-6-luna), for the same message and the same three questions.
"""

from tactus.decisions.decision_declaration import decision_declaration_from_configuration
from tactus.decisions.question_definitions import question_definition_from_builder_options

JEV_RESPONSE = {
    "model": "jev-1.14.0",
    "answers": {
        "wants_refund": {"type": "noul", "noul": 0.98},
        "queue": {
            "type": "choice",
            "choice": "billing",
            "confidence": 1.0,
            "probabilities": {"billing": 1.0, "technical": 0.0, "sales": 0.0},
        },
        "urgency": {
            "type": "score",
            "score": 2.0,
            "confidence": 1.0,
            "legend": {
                "0": "low",
                "1": "medium",
                "2": "high: threatens to leave or has a deadline",
            },
            "probabilities": {"0": 0.0, "1": 0.0, "2": 1.0},
        },
    },
    "usage": {"input_tokens": 405, "output_tokens": 72},
}

OPENAI_RESPONSE = {
    "model": "gpt-6-luna",
    "answers": [
        {"type": "predicate", "name": "wants_refund", "probability": 1.0},
        {
            "type": "choice",
            "name": "queue",
            "choice": "billing",
            "probabilities": [
                {"value": "billing", "probability": 1.0},
                {"value": "technical", "probability": 0.0},
                {"value": "sales", "probability": 0.0},
            ],
            "confidence": 1.0,
        },
        {
            "type": "score",
            "name": "urgency",
            "score": 2.0,
            "probabilities": [
                {"value": 0, "label": "low", "probability": 0.0},
                {"value": 1, "label": "medium", "probability": 0.0},
                {"value": 2, "label": "high", "probability": 1.0},
            ],
            "confidence": 1.0,
        },
    ],
    "usage": {
        "input_tokens": 413,
        "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
        "output_tokens": 0,
        "output_tokens_details": {"reasoning_tokens": 0},
        "total_tokens": 413,
    },
}


def triage_configuration(provider: str, model: str) -> dict:
    return {
        "provider": provider,
        "model": model,
        "questions": {
            "wants_refund": question_definition_from_builder_options(
                "yes_no",
                {
                    1: "The customer is asking for a refund.",
                    "yes": "They ask for money back",
                    "no": "They only ask why they were charged",
                    "yes_above": 0.7,
                    "no_below": 0.3,
                },
            ),
            "queue": question_definition_from_builder_options(
                "choice",
                {
                    1: "Which queue should handle this message?",
                    "options": {
                        "billing": "Charges, refunds, invoices",
                        "technical": "Product not working",
                        "sales": True,
                    },
                },
            ),
            "urgency": question_definition_from_builder_options(
                "score",
                {
                    1: "How urgent is this message?",
                    "levels": ["low", "medium", {"high": "Threatens to leave or has a deadline"}],
                    "unsure_below": 0.5,
                },
            ),
        },
    }


def triage_declaration(provider: str = "typesafe", model: str = "jev-1.14.0"):
    return decision_declaration_from_configuration("triage", triage_configuration(provider, model))
