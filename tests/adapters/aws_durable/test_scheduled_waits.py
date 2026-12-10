import json
from datetime import datetime, timedelta, timezone

from aws_durable_execution_sdk_python.lambda_service import OperationType

from tests.adapters.aws_durable.support import (
    build_handler,
    python_modules_configurator,
    run_to_completion,
)

DEFER_PROCEDURE = """
Procedure {
    input = { resume_at = field.string{required = true} },
    output = { result = field.string{required = true} },
    function(input)
        local before = Step.checkpoint(function() return "before" end)
        local deferred = Procedure.defer({
            key = "cooldown",
            resume_at = input.resume_at,
            reason = "wait out the cooldown",
        })
        return { result = before .. ":" .. tostring(deferred.completed) }
    end
}
"""

DEFER_WITH_VARYING_REQUEST_PROCEDURE = """
local probe = require("probe")

Procedure {
    input = { resume_at = field.string{required = true} },
    output = { result = field.string{required = true} },
    function(input)
        local attempt = probe.next_attempt()
        local resume_at = input.resume_at
        local key = "cooldown"
        if probe.vary == "key" then key = "cooldown-" .. tostring(attempt) end
        if probe.vary == "resume_at" and attempt > 1 then resume_at = probe.later_resume_at end
        Procedure.defer({ key = key, resume_at = resume_at, reason = "cooling off" })
        return { result = "done" }
    end
}
"""


def iso_utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def wait_operations(result):
    return [
        operation
        for operation in result.operations
        if operation.operation_type is OperationType.WAIT
    ]


def test_future_resume_at_becomes_a_durable_wait_for_the_remaining_duration():
    resume_at = datetime.now(timezone.utc) + timedelta(hours=2)
    handler = build_handler(DEFER_PROCEDURE)

    result = run_to_completion(handler, {"resume_at": iso_utc(resume_at)})

    assert result.status.value == "SUCCEEDED", result.error
    assert json.loads(result.result) == {"result": "before:true"}
    waits = wait_operations(result)
    assert [wait.name for wait in waits] == ["00001_scheduled_continuation"]
    assert (
        2 * 3600 - 120
        <= waits[0].scheduled_end_timestamp.timestamp() - waits[0].start_timestamp.timestamp()
        <= 2 * 3600 + 5
    )


def test_past_due_resume_at_skips_the_wait():
    handler = build_handler(DEFER_PROCEDURE)

    result = run_to_completion(handler, {"resume_at": "2000-01-01T00:00:00Z"})

    assert result.status.value == "SUCCEEDED", result.error
    assert json.loads(result.result) == {"result": "before:true"}
    assert wait_operations(result) == []


def varying_handler(vary: str):
    attempts = {"count": 0}

    def next_attempt():
        attempts["count"] += 1
        return attempts["count"]

    later = iso_utc(datetime.now(timezone.utc) + timedelta(hours=5))
    return build_handler(
        DEFER_WITH_VARYING_REQUEST_PROCEDURE,
        runtime_configurator=python_modules_configurator(
            {"probe": {"next_attempt": next_attempt, "vary": vary, "later_resume_at": later}}
        ),
    )


def test_replay_with_a_mutated_key_fails_closed():
    handler = varying_handler("key")
    resume_at = iso_utc(datetime.now(timezone.utc) + timedelta(hours=1))

    result = run_to_completion(handler, {"resume_at": resume_at})

    assert result.status.value == "FAILED"
    assert "Scheduled continuation conflict" in result.error.message


def test_replay_with_a_mutated_resume_at_fails_closed():
    handler = varying_handler("resume_at")
    resume_at = iso_utc(datetime.now(timezone.utc) + timedelta(hours=1))

    result = run_to_completion(handler, {"resume_at": resume_at})

    assert result.status.value == "FAILED"
    assert "Scheduled continuation conflict" in result.error.message


def test_replay_with_an_unchanged_request_completes():
    handler = varying_handler("none")
    resume_at = iso_utc(datetime.now(timezone.utc) + timedelta(hours=1))

    result = run_to_completion(handler, {"resume_at": resume_at})

    assert result.status.value == "SUCCEEDED", result.error
