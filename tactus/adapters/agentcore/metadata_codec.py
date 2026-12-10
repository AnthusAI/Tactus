"""Kept for existing imports; the codec now lives in tactus.adapters.metadata_codec."""

from tactus.adapters.metadata_codec import (  # noqa: F401
    MODEL_FIELDS_KEY,
    MODEL_MARKER_KEY,
    decode_checkpoint_entry,
    decode_procedure_metadata,
    encode_checkpoint_entry,
    encode_procedure_metadata,
)
