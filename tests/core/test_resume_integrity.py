import json
import logging
import os
import stat
from datetime import datetime, timezone

import pytest

from tactus.adapters.file_storage import FileStorage
from tactus.adapters.memory import MemoryStorage
from tactus.core import state_integrity
from tactus.core.exceptions import ProcedureWaitingForHuman
from tactus.core.runtime import TactusRuntime
from tactus.protocols.models import HITLResponse

PROCEDURE_ID = "pay"

TWO_APPROVALS = """
Procedure {
    input = { amount = field.number{required = true} },
    function(input)
        local first = Human.approve("First approval?")
        local second = Human.approve("Second approval?")
        return { first = first, second = second, amount = input.amount }
    end
}
"""


class ScriptedHuman:
    def __init__(self, answers):
        self.answers = list(answers)
        self.asked = 0

    def request_interaction(self, procedure_id, request, execution_context=None):
        self.asked += 1
        if not self.answers:
            raise ProcedureWaitingForHuman(procedure_id, f"approval-{self.asked}")
        return HITLResponse(
            value=self.answers.pop(0), responded_at=datetime.now(timezone.utc), timed_out=False
        )


def runtime_for(storage, human, source_file=None, **options):
    return TactusRuntime(
        procedure_id=PROCEDURE_ID,
        storage_backend=storage,
        hitl_handler=human,
        source_file_path=str(source_file) if source_file else None,
        **options,
    )


async def run(storage, human, source=TWO_APPROVALS, inputs=None, source_file=None, **options):
    runtime = runtime_for(storage, human, source_file, **options)
    return await runtime.execute(source, context=inputs or {"amount": 5}, format="lua")


async def pause_after_first_answer(storage, first_answer=False, source_file=None, **options):
    result = await run(storage, ScriptedHuman([first_answer]), source_file=source_file, **options)
    assert result["status"] == "WAITING_FOR_HUMAN", result
    return result


def state_file(storage_dir):
    return storage_dir / f"{PROCEDURE_ID}.json"


@pytest.mark.asyncio
async def test_a_tampered_recorded_answer_is_refused(tmp_path):
    storage = FileStorage(str(tmp_path))
    await pause_after_first_answer(storage, first_answer=False)
    saved = json.loads(state_file(tmp_path).read_text())
    assert saved["execution_log"][0]["result"]["value"] is False
    saved["execution_log"][0]["result"]["value"] = True
    state_file(tmp_path).write_text(json.dumps(saved))

    human = ScriptedHuman([True, True])
    result = await run(FileStorage(str(tmp_path)), human)

    assert result["success"] is False
    assert "pay.json" in result["error"]
    assert "--accept-unverified-state" in result["error"]
    assert human.asked == 0


@pytest.mark.asyncio
async def test_accepting_unverified_state_loads_tampered_state_with_a_warning(tmp_path, caplog):
    storage = FileStorage(str(tmp_path))
    await pause_after_first_answer(storage, first_answer=False)
    saved = json.loads(state_file(tmp_path).read_text())
    saved["execution_log"][0]["result"]["value"] = True
    state_file(tmp_path).write_text(json.dumps(saved))

    caplog.set_level(logging.WARNING)
    result = await run(FileStorage(str(tmp_path)), ScriptedHuman([True]), accept_unverified_state=True)

    assert result["success"] is True, result
    assert result["result"]["first"] is True
    assert "does not match its signature" in caplog.text
    assert state_integrity.INTEGRITY_FIELD_NAME in json.loads(state_file(tmp_path).read_text())


@pytest.mark.asyncio
async def test_a_checkpoint_file_copied_from_another_run_is_refused(tmp_path):
    storage = FileStorage(str(tmp_path))
    await pause_after_first_answer(storage)
    other = tmp_path / "other.json"
    other.write_text(state_file(tmp_path).read_text())
    with pytest.raises(state_integrity.UnverifiedStateError):
        FileStorage(str(tmp_path)).load_procedure_metadata("other")


@pytest.mark.asyncio
async def test_an_untampered_run_resumes_and_replays_the_recorded_answer(tmp_path):
    await pause_after_first_answer(FileStorage(str(tmp_path)), first_answer=False)
    human = ScriptedHuman([True])
    result = await run(FileStorage(str(tmp_path)), human)
    assert result["success"] is True, result
    assert result["result"]["first"] is False
    assert result["result"]["second"] is True
    assert human.asked == 1


@pytest.mark.asyncio
async def test_unsigned_state_from_an_older_version_loads_with_a_warning_and_is_signed_on_write(
    tmp_path, caplog
):
    storage = FileStorage(str(tmp_path))
    await pause_after_first_answer(storage)
    legacy = json.loads(state_file(tmp_path).read_text())
    legacy.pop(state_integrity.INTEGRITY_FIELD_NAME)
    legacy.pop("resume_binding")
    for entry in legacy["execution_log"]:
        entry["run_id"] = None
        entry["input_hash"] = None
    state_file(tmp_path).write_text(json.dumps(legacy))

    caplog.set_level(logging.WARNING)
    human = ScriptedHuman([True])
    result = await run(FileStorage(str(tmp_path)), human)

    assert result["success"] is True, result
    assert result["result"]["first"] is False
    assert "has no signature" in caplog.text
    assert state_integrity.INTEGRITY_FIELD_NAME in json.loads(state_file(tmp_path).read_text())


def test_the_integrity_key_is_created_private_and_reused(isolate_integrity_key):
    key = state_integrity.integrity_key()
    assert len(key) == 32
    assert stat.S_IMODE(os.stat(isolate_integrity_key).st_mode) == 0o600
    state_integrity.forget_cached_keys_and_warnings()
    assert state_integrity.integrity_key() == key


def test_a_host_without_a_key_runs_unsigned_with_one_warning(monkeypatch, tmp_path, caplog):
    monkeypatch.delenv(state_integrity.INTEGRITY_KEY_FILE_ENVIRONMENT_VARIABLE)
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "fn")
    state_integrity.forget_cached_keys_and_warnings()
    caplog.set_level(logging.WARNING)
    storage = FileStorage(str(tmp_path))
    storage.append_policy_event("run", {"record_type": "policy_event", "n": 1})
    storage.append_policy_event("run", {"record_type": "policy_event", "n": 2})
    assert [event["n"] for event in storage.load_policy_events("run")] == [1, 2]
    assert caplog.text.count("not being signed") == 1
    assert "_chain_mac" not in (tmp_path / "run.policy-events.jsonl").read_text()
