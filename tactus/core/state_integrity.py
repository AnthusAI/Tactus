"""
Tamper evidence for saved run state.

Saved checkpoint files and policy history files live inside the project, where
anything that can edit the project can also edit them. Each is therefore signed
with an operator secret that lives outside the project: a random key in the
operator's home folder (or the file named by TACTUS_INTEGRITY_KEY_FILE). A saved
file that does not match its signature is refused instead of resumed.

Hosts that have no writable home folder and no configured key file (a Lambda
function, an AgentCore runtime) run without signing and warn once; they keep
their state in managed storage rather than in editable project files.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
from pathlib import Path
from typing import Any, Mapping, Optional

logger = logging.getLogger(__name__)

INTEGRITY_KEY_FILE_ENVIRONMENT_VARIABLE = "TACTUS_INTEGRITY_KEY_FILE"
DEFAULT_INTEGRITY_KEY_FILE = Path("~/.tactus/integrity.key")
INTEGRITY_FIELD_NAME = "integrity"
CHAIN_PREVIOUS_FIELD_NAME = "_chain_prev"
CHAIN_DIGEST_FIELD_NAME = "_chain_mac"
SIGNATURE_ALGORITHM_NAME = "hmac-sha256"
ACCEPT_UNVERIFIED_STATE_FLAG = "--accept-unverified-state"
HOSTED_RUNTIME_ENVIRONMENT_VARIABLES = (
    "AWS_LAMBDA_FUNCTION_NAME",
    "AWS_LAMBDA_RUNTIME_API",
    "AGENT_RUNTIME_ARN",
    "BEDROCK_AGENTCORE_RUNTIME",
)

_state_lock = threading.Lock()
_key_by_path: dict[str, Optional[bytes]] = {}
_warnings_already_given: set[str] = set()


class UnverifiedStateError(RuntimeError):
    """Saved state does not match its signature, so the run does not resume from it."""


def warn_once(warning_identity: str, message: str) -> None:
    with _state_lock:
        if warning_identity in _warnings_already_given:
            return
        _warnings_already_given.add(warning_identity)
    logger.warning(message)


def forget_cached_keys_and_warnings() -> None:
    with _state_lock:
        _key_by_path.clear()
        _warnings_already_given.clear()


def integrity_key_path() -> Optional[Path]:
    configured_path = os.environ.get(INTEGRITY_KEY_FILE_ENVIRONMENT_VARIABLE)
    if configured_path:
        return Path(configured_path).expanduser()
    if any(os.environ.get(name) for name in HOSTED_RUNTIME_ENVIRONMENT_VARIABLES):
        return None
    return DEFAULT_INTEGRITY_KEY_FILE.expanduser()


def _read_or_create_key(key_path: Path) -> Optional[bytes]:
    try:
        existing_key = key_path.read_bytes()
        if existing_key:
            return existing_key
    except FileNotFoundError:
        pass
    except OSError as read_error:
        warn_once(
            f"key-unreadable:{key_path}",
            f"Saved state is not being signed: the integrity key {key_path} could not be "
            f"read ({read_error}).",
        )
        return None
    try:
        key_path.parent.mkdir(parents=True, exist_ok=True)
        new_key = secrets.token_bytes(32)
        file_descriptor = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(file_descriptor, "wb") as key_file:
            key_file.write(new_key)
        return new_key
    except FileExistsError:
        try:
            return key_path.read_bytes() or None
        except OSError:
            return None
    except OSError as create_error:
        warn_once(
            f"key-uncreatable:{key_path}",
            f"Saved state is not being signed: no integrity key exists at {key_path} and one "
            f"could not be created ({create_error}).",
        )
        return None


def integrity_key() -> Optional[bytes]:
    key_path = integrity_key_path()
    if key_path is None:
        warn_once(
            "no-key-on-hosted-runtime",
            "Saved state is not being signed: this host has no integrity key configured. "
            f"Set {INTEGRITY_KEY_FILE_ENVIRONMENT_VARIABLE} to a key file to turn signing on.",
        )
        return None
    cache_identity = str(key_path)
    with _state_lock:
        if cache_identity in _key_by_path:
            return _key_by_path[cache_identity]
    key = _read_or_create_key(key_path)
    with _state_lock:
        _key_by_path[cache_identity] = key
    return key


def canonical_json(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")


def message_authentication_code(key: bytes, *parts: bytes) -> str:
    keyed_hash = hmac.new(key, digestmod=hashlib.sha256)
    for part in parts:
        keyed_hash.update(len(part).to_bytes(8, "big"))
        keyed_hash.update(part)
    return keyed_hash.hexdigest()


def sign_state_document(document: Mapping[str, Any], record_name: str) -> dict[str, Any]:
    """Return the document, as stored JSON would read back, with its signature added."""
    plain_document = json.loads(json.dumps(document, default=str))
    plain_document.pop(INTEGRITY_FIELD_NAME, None)
    key = integrity_key()
    if key is None:
        return plain_document
    plain_document[INTEGRITY_FIELD_NAME] = {
        "alg": SIGNATURE_ALGORITHM_NAME,
        "mac": message_authentication_code(
            key, record_name.encode("utf-8"), canonical_json(plain_document)
        ),
    }
    return plain_document


def verify_state_document(
    document: dict[str, Any],
    record_name: str,
    file_label: str,
    *,
    accept_unverified_state: bool = False,
) -> dict[str, Any]:
    """Check a loaded state document against its signature and return it without the signature."""
    signature = document.pop(INTEGRITY_FIELD_NAME, None)
    key = integrity_key()
    if key is None:
        return document
    if signature is None:
        warn_once(
            f"unsigned:{file_label}",
            f"Saved state {file_label} has no signature (it was written by an older version). "
            "It loads now and is signed the next time it is saved.",
        )
        return document
    expected_mac = message_authentication_code(
        key, record_name.encode("utf-8"), canonical_json(document)
    )
    recorded_mac = signature.get("mac") if isinstance(signature, Mapping) else None
    if isinstance(recorded_mac, str) and hmac.compare_digest(recorded_mac, expected_mac):
        return document
    refusal = (
        f"Saved state {file_label} does not match its signature, so it was changed outside "
        f"Tactus or written under a different integrity key. The run does not resume from it. "
        f"Use {ACCEPT_UNVERIFIED_STATE_FLAG} to load it anyway."
    )
    if accept_unverified_state:
        logger.warning("%s Loading it anyway.", refusal.split(" The run does not")[0])
        return document
    raise UnverifiedStateError(refusal)


def chain_entry(record: Mapping[str, Any], previous_digest: str, key: bytes) -> dict[str, Any]:
    plain_record = json.loads(json.dumps(record, default=str))
    plain_record.pop(CHAIN_PREVIOUS_FIELD_NAME, None)
    plain_record.pop(CHAIN_DIGEST_FIELD_NAME, None)
    digest = message_authentication_code(
        key, previous_digest.encode("utf-8"), canonical_json(plain_record)
    )
    return {
        **plain_record,
        CHAIN_PREVIOUS_FIELD_NAME: previous_digest,
        CHAIN_DIGEST_FIELD_NAME: digest,
    }


def verified_chain_records(
    records: list[dict[str, Any]],
    head: Optional[Mapping[str, Any]],
    file_label: str,
    *,
    accept_unverified_state: bool = False,
) -> list[dict[str, Any]]:
    """Verify a hash chain of records and return the records without chain fields.

    Records written before chaining existed come first and load with a warning. Every
    record after the first chained one must continue the chain, and the chain must end
    at the head kept beside the file (or one entry before it, after an interrupted write).
    """
    key = integrity_key()
    plain_records = [
        {
            field: value
            for field, value in record.items()
            if field not in (CHAIN_PREVIOUS_FIELD_NAME, CHAIN_DIGEST_FIELD_NAME)
        }
        for record in records
    ]
    if key is None:
        return plain_records
    problems: list[str] = []
    previous_digest = ""
    digests_in_order: list[str] = []
    legacy_count = 0
    for line_position, record in enumerate(records, start=1):
        if CHAIN_DIGEST_FIELD_NAME not in record:
            if digests_in_order:
                problems.append(f"entry {line_position} is not part of the signed chain")
                break
            legacy_count += 1
            continue
        expected_record = chain_entry(record, previous_digest, key)
        if (
            record.get(CHAIN_PREVIOUS_FIELD_NAME) != previous_digest
            or record.get(CHAIN_DIGEST_FIELD_NAME) != expected_record[CHAIN_DIGEST_FIELD_NAME]
        ):
            problems.append(f"entry {line_position} was removed, reordered or edited")
            break
        previous_digest = expected_record[CHAIN_DIGEST_FIELD_NAME]
        digests_in_order.append(previous_digest)
    if not problems:
        head_digest = head.get("mac") if isinstance(head, Mapping) else None
        if digests_in_order or head_digest:
            allowed_head_digests: set[Optional[str]] = (
                {digests_in_order[-1]} if digests_in_order else set()
            )
            if len(digests_in_order) >= 2:
                allowed_head_digests.add(digests_in_order[-2])
            if len(digests_in_order) == 1:
                allowed_head_digests.add(None)
            if head_digest not in allowed_head_digests:
                problems.append("entries were removed from its end or its head is missing")
    if problems:
        refusal = (
            f"Saved policy history {file_label} does not match its signature: "
            f"{problems[0]}. The run does not resume from it. "
            f"Use {ACCEPT_UNVERIFIED_STATE_FLAG} to load it anyway."
        )
        if accept_unverified_state:
            logger.warning(
                "Saved policy history %s does not match its signature; loading it.", file_label
            )
            return plain_records
        raise UnverifiedStateError(refusal)
    if legacy_count:
        warn_once(
            f"unsigned-history:{file_label}",
            f"Saved policy history {file_label} has {legacy_count} unsigned entries (written by "
            "an older version). They load now; new entries are signed.",
        )
    return plain_records
