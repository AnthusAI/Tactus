"""Converts checkpoint results to and from the JSON saved by durable steps.

Only plain JSON values and the known Tactus result models survive a round trip, so a
result returned on the first run is identical to the one returned on replay.
"""

import json
from typing import Any, Dict

from tactus.adapters.aws_durable.errors import DurableResultNotSerializableError

MODEL_MARKER_KEY = "__tactus_model__"
MODEL_FIELDS_KEY = "fields"


def _known_result_models() -> Dict[str, Any]:
    from tactus.protocols.models import HITLResponse
    from tactus.protocols.result import TactusResult

    return {"TactusResult": TactusResult, "HITLResponse": HITLResponse}


def _lua_table_to_python(value: Any) -> Any:
    from tactus.core.dsl_stubs import lua_table_to_dict

    return lua_table_to_dict(value)


def encode_checkpoint_result(value: Any, step_name: str, checkpoint_type: str) -> Any:
    """Return a JSON-safe structure for value or raise a clear serialization error."""

    def encode(node: Any) -> Any:
        if node is None or isinstance(node, (bool, int, float, str)):
            return node
        if isinstance(node, dict):
            return {str(key): encode(item) for key, item in node.items()}
        if isinstance(node, (list, tuple)):
            return [encode(item) for item in node]
        for model_name, model_class in _known_result_models().items():
            if isinstance(node, model_class):
                return {
                    MODEL_MARKER_KEY: model_name,
                    MODEL_FIELDS_KEY: json.loads(node.model_dump_json()),
                }
        if hasattr(node, "items") and not isinstance(node, (dict, list)):
            return encode(_lua_table_to_python(node))
        raise DurableResultNotSerializableError(step_name, checkpoint_type, type(node).__name__)

    try:
        return encode(value)
    except DurableResultNotSerializableError:
        raise
    except (TypeError, ValueError) as error:
        raise DurableResultNotSerializableError(
            step_name, checkpoint_type, f"{type(value).__name__} ({error})"
        ) from error


def decode_checkpoint_result(value: Any) -> Any:
    """Rebuild known Tactus result models from the saved JSON structure."""
    if isinstance(value, dict):
        model_name = value.get(MODEL_MARKER_KEY)
        if model_name is not None and MODEL_FIELDS_KEY in value:
            model_class = _known_result_models()[model_name]
            return model_class.model_validate(value[MODEL_FIELDS_KEY])
        return {key: decode_checkpoint_result(item) for key, item in value.items()}
    if isinstance(value, list):
        return [decode_checkpoint_result(item) for item in value]
    return value


def serialized_size_in_bytes(encoded_value: Any) -> int:
    """Size of the UTF-8 JSON text the SDK saves for this value."""
    return len(json.dumps(encoded_value).encode("utf-8"))
