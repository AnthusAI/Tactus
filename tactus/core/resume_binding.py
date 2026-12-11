"""
Ties a saved run to the procedure source and the inputs it started with.

The first time a run saves state, the source (the .tac text plus its sidecar
configuration, when there is one), the inputs and the Tactus version are recorded
beside the saved checkpoints. A later start of the same run compares them:

- Changed source refuses to resume unless the operator accepts the change.
- Changed inputs refuse to resume a paused or unfinished run unless accepted.
- Changed inputs on a run that already finished start a fresh run; the earlier
  result is never handed back for different inputs.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

from tactus.core.exceptions import TactusRuntimeError

ACCEPT_CHANGED_SOURCE_FLAG = "--accept-changed-source"
ACCEPT_CHANGED_INPUTS_FLAG = "--accept-changed-inputs"
COMPLETED_STATUS = "COMPLETED"


class ResumeRefusedError(TactusRuntimeError):
    """A saved run no longer matches what is being run, so it is not resumed."""


class SourceChangedWhilePausedError(ResumeRefusedError):
    pass


class InputsChangedWhilePausedError(ResumeRefusedError):
    pass


def default_procedure_id_for_file(procedure_file: Path) -> str:
    """Name a run after its file and where the file lives, so same-named files stay apart."""
    resolved_path = str(Path(procedure_file).expanduser().resolve())
    location_digest = hashlib.sha256(resolved_path.encode("utf-8")).hexdigest()[:8]
    return f"cli-{Path(procedure_file).stem}-{location_digest}"


def tactus_version() -> str:
    from tactus import __version__

    return __version__


def sidecar_configuration_path(source_file_path: Optional[str]) -> Optional[Path]:
    if not source_file_path:
        return None
    source_path = Path(source_file_path)
    for candidate_suffix in (".yml", ".yaml"):
        candidate_path = source_path.with_name(source_path.name + candidate_suffix)
        if candidate_path.is_file():
            return candidate_path
    return None


def source_fingerprint(source_text: str, source_file_path: Optional[str]) -> str:
    sidecar_path = sidecar_configuration_path(source_file_path)
    sidecar_text = ""
    if sidecar_path is not None:
        try:
            sidecar_text = sidecar_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            sidecar_text = ""
    digest = hashlib.sha256()
    digest.update(source_text.encode("utf-8"))
    digest.update(b"\0sidecar\0")
    digest.update(sidecar_text.encode("utf-8"))
    return "sha256:" + digest.hexdigest()


def input_fingerprint(input_values: Optional[Mapping[str, Any]]) -> str:
    canonical_text = json.dumps(
        dict(input_values or {}), sort_keys=True, separators=(",", ":"), default=str
    )
    return "sha256:" + hashlib.sha256(canonical_text.encode("utf-8")).hexdigest()


def new_binding(
    source_hash: str, input_hash: str, run_id: Optional[str]
) -> dict[str, Any]:
    return {
        "source_hash": source_hash,
        "input_hash": input_hash,
        "tactus_version": tactus_version(),
        "run_id": run_id,
    }


@dataclass
class BindingDecision:
    binding: dict[str, Any]
    start_fresh: bool = False
    notice: Optional[str] = None


def decide_how_to_continue(
    *,
    saved_binding: Optional[Mapping[str, Any]],
    has_saved_checkpoints: bool,
    run_is_completed: bool,
    source_hash: str,
    input_hash: str,
    requested_run_id: Optional[str],
    accept_changed_source: bool,
    accept_changed_inputs: bool,
    allow_new_run_id: bool,
    saved_work_is_resuming: bool,
) -> BindingDecision:
    """Compare a saved run with the source and inputs being run now."""
    if not has_saved_checkpoints or not saved_work_is_resuming:
        run_id = requested_run_id
        if run_id is None and allow_new_run_id:
            run_id = str(uuid.uuid4())
        return BindingDecision(new_binding(source_hash, input_hash, run_id))

    if not saved_binding:
        return BindingDecision(new_binding(source_hash, input_hash, requested_run_id))

    saved_run_id = saved_binding.get("run_id")
    binding = dict(saved_binding)
    binding["run_id"] = requested_run_id or saved_run_id
    source_changed = saved_binding.get("source_hash") != source_hash
    inputs_changed = saved_binding.get("input_hash") != input_hash

    if inputs_changed and run_is_completed:
        run_id = requested_run_id
        if run_id is None and allow_new_run_id:
            run_id = str(uuid.uuid4())
        return BindingDecision(
            new_binding(source_hash, input_hash, run_id),
            start_fresh=True,
            notice=(
                "The inputs differ from the earlier finished run of this procedure, so this "
                "starts a fresh run instead of returning the earlier result."
            ),
        )
    if source_changed and not accept_changed_source:
        raise SourceChangedWhilePausedError(
            "The procedure source (or its sidecar configuration) changed since this run "
            "saved its progress, so the run does not resume against the new code. Use "
            f"{ACCEPT_CHANGED_SOURCE_FLAG} to resume with the changed source, or use a "
            "different --session to start a new run."
        )
    if inputs_changed and not accept_changed_inputs:
        raise InputsChangedWhilePausedError(
            "The inputs differ from the inputs this unfinished run started with, so the run "
            f"does not resume with them. Use {ACCEPT_CHANGED_INPUTS_FLAG} to resume with the "
            "new inputs, or use a different --session to start a new run."
        )
    binding["source_hash"] = source_hash
    binding["input_hash"] = input_hash
    binding["tactus_version"] = tactus_version()
    return BindingDecision(binding)
