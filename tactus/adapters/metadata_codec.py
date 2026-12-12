"""Converts procedure metadata to and from plain JSON documents.

Only plain JSON values and the known Tactus result models survive a round trip.
"""

import json
from typing import Any, Dict

from tactus.protocols.models import CheckpointEntry, ProcedureMetadata

MODEL_MARKER_KEY = "__tactus_model__"
MODEL_FIELDS_KEY = "fields"


def _known_result_models() -> Dict[str, Any]:
    from tactus.protocols.models import HITLResponse
    from tactus.protocols.result import TactusResult

    return {"TactusResult": TactusResult, "HITLResponse": HITLResponse}


def _encode_value(node: Any) -> Any:
    if node is None or isinstance(node, (bool, int, float, str)):
        return node
    if isinstance(node, dict):
        return {str(key): _encode_value(item) for key, item in node.items()}
    if isinstance(node, (list, tuple)):
        return [_encode_value(item) for item in node]
    for model_name, model_class in _known_result_models().items():
        if isinstance(node, model_class):
            return {
                MODEL_MARKER_KEY: model_name,
                MODEL_FIELDS_KEY: json.loads(node.model_dump_json()),
            }
    if hasattr(node, "model_dump_json"):
        return json.loads(node.model_dump_json())
    if hasattr(node, "items"):
        from tactus.core.dsl_stubs import lua_table_to_dict

        return _encode_value(lua_table_to_dict(node))
    return str(node)


def _decode_value(node: Any) -> Any:
    if isinstance(node, dict):
        model_name = node.get(MODEL_MARKER_KEY)
        if model_name is not None and MODEL_FIELDS_KEY in node:
            return _known_result_models()[model_name].model_validate(node[MODEL_FIELDS_KEY])
        return {key: _decode_value(item) for key, item in node.items()}
    if isinstance(node, list):
        return [_decode_value(item) for item in node]
    return node


def encode_checkpoint_entry(entry: CheckpointEntry) -> Dict[str, Any]:
    document = json.loads(entry.model_dump_json(exclude={"result", "captured_vars"}))
    document["result"] = _encode_value(entry.result)
    document["captured_vars"] = _encode_value(entry.captured_vars)
    return document


def decode_checkpoint_entry(document: Dict[str, Any]) -> CheckpointEntry:
    decoded = dict(document)
    decoded["result"] = _decode_value(decoded.get("result"))
    decoded["captured_vars"] = _decode_value(decoded.get("captured_vars"))
    return CheckpointEntry.model_validate(decoded)


def encode_procedure_metadata(metadata: ProcedureMetadata) -> Dict[str, Any]:
    return {
        "procedure_id": metadata.procedure_id,
        "execution_log": [encode_checkpoint_entry(entry) for entry in metadata.execution_log],
        "replay_index": metadata.replay_index,
        "state": _encode_value(metadata.state),
        "lua_state": _encode_value(metadata.lua_state),
        "agent_histories": _encode_value(metadata.agent_histories),
        "status": metadata.status,
        "waiting_on_message_id": metadata.waiting_on_message_id,
        "paused_procedure_source": dict(metadata.paused_procedure_source),
    }


def decode_procedure_metadata(document: Dict[str, Any]) -> ProcedureMetadata:
    return ProcedureMetadata(
        procedure_id=document["procedure_id"],
        execution_log=[decode_checkpoint_entry(entry) for entry in document["execution_log"]],
        replay_index=document.get("replay_index", 0),
        state=_decode_value(document.get("state", {})),
        lua_state=_decode_value(document.get("lua_state", {})),
        agent_histories=_decode_value(document.get("agent_histories", {})),
        status=document.get("status", "RUNNING"),
        waiting_on_message_id=document.get("waiting_on_message_id"),
        paused_procedure_source=dict(document.get("paused_procedure_source") or {}),
    )
