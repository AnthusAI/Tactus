"""
The evidence a decision is asked about: a string, a table of named parts, or a
conversation.

Evidence is sent to the provider and nowhere else. It is never written to the
policy history, the checkpoint or the run log.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Mapping, Optional


class DecisionEvidenceError(ValueError):
    pass


@dataclass(frozen=True)
class ConversationMessage:
    role: str
    text: str


@dataclass(frozen=True)
class DecisionEvidence:
    text: Optional[str] = None
    named_parts: Optional[Any] = None
    conversation: Optional[tuple[ConversationMessage, ...]] = None

    def as_one_text(self) -> str:
        if self.text is not None:
            return self.text
        if self.conversation is not None:
            return "\n".join(f"{message.role}: {message.text}" for message in self.conversation)
        return json.dumps(self.named_parts, sort_keys=True, default=str, ensure_ascii=False)


def decision_evidence_from(evidence_value: Any) -> DecisionEvidence:
    if isinstance(evidence_value, str):
        if not evidence_value.strip():
            raise DecisionEvidenceError("a decision needs evidence; the string given is empty")
        return DecisionEvidence(text=evidence_value)
    if _is_a_conversation(evidence_value):
        return DecisionEvidence(
            conversation=tuple(
                ConversationMessage(
                    role=str(message["role"]), text=_message_content_as_text(message["content"])
                )
                for message in evidence_value
            )
        )
    if isinstance(evidence_value, (Mapping, list, tuple)) and len(evidence_value) > 0:
        return DecisionEvidence(named_parts=_json_compatible(evidence_value))
    raise DecisionEvidenceError(
        "a decision needs evidence: a string, a table of named parts, or a message history"
    )


def _is_a_conversation(evidence_value: Any) -> bool:
    return (
        isinstance(evidence_value, (list, tuple))
        and len(evidence_value) > 0
        and all(
            isinstance(message, Mapping)
            and isinstance(message.get("role"), str)
            and "content" in message
            for message in evidence_value
        )
    )


def _message_content_as_text(message_content: Any) -> str:
    if isinstance(message_content, str):
        return message_content
    return json.dumps(
        _json_compatible(message_content), sort_keys=True, default=str, ensure_ascii=False
    )


def _json_compatible(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_compatible(nested_value) for key, nested_value in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_compatible(nested_value) for nested_value in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value
