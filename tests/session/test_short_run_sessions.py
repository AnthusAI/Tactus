import json
import threading
import time
from pathlib import Path

import pytest

from tactus.adapters.file_storage import FileStorage
from tactus.dspy.history import trim_saved_messages
from tactus.session import (
    DynamoDbSessionLock,
    DynamoDbSessionStorage,
    FileSessionLock,
    SessionLockTimeout,
    ShortRunHost,
)
from tests.session.support import FakeSessionTable

SUPPORT_AGENT_PATH = (
    Path(__file__).resolve().parents[2] / "examples" / "87-short-run-support-agent.tac"
)

REMEMBERING_PROCEDURE = """
local done = require("tactus.tools.done")
desk = Agent { provider = "openai", model = "gpt-6-luna", system_prompt = "Desk.", tools = { done } }
Procedure {
    input = { text = field.string{required = true} },
    output = { runs = field.number{required = true} },
    function(input)
        State.increment("runs")
        desk({message = input.text})
        return { runs = State.get("runs") }
    end
}
"""

CHECKPOINTING_PROCEDURE = """
Procedure {
    input = { resume_at = field.string{required = true}, wait = field.boolean{default = false} },
    function(input)
        State.increment("runs")
        if input.wait then
            Procedure.defer({key = "cooling-off", resume_at = input.resume_at, reason = "wait"})
        end
        return { runs = State.get("runs") }
    end
}
"""

FAILING_PROCEDURE = """
Procedure {
    function(input)
        State.increment("attempts")
        error("deliberate failure")
    end
}
"""


def email(identifier, now_epoch, body="hello"):
    return {
        "kind": "email",
        "id": identifier,
        "from": "ada@example.org",
        "subject": "Refund please",
        "body": body,
        "now_epoch": now_epoch,
    }


def write_procedure(directory: Path, source: str) -> Path:
    procedure_path = directory / "procedure.tac"
    procedure_path.write_text(source)
    return procedure_path


def test_state_and_conversation_carry_over_between_runs_in_separate_hosts(tmp_path):
    procedure_path = write_procedure(tmp_path, REMEMBERING_PROCEDURE)
    for text in ["first", "second", "third"]:
        host = ShortRunHost(
            procedure_path, FileStorage(storage_dir=str(tmp_path)), mock_all_agents=True
        )
        outcome = host.handle("desk", {"text": text})
        assert outcome.completed
    assert outcome.result["runs"] == 3
    saved = json.loads((tmp_path / "desk.json").read_text())
    saved_user_messages = [
        m["content"] for m in saved["agent_histories"]["desk"] if m["role"] == "user"
    ]
    assert saved_user_messages == ["first", "second", "third"]
    assert saved["execution_log"] == []
    assert saved["status"] == "COMPLETED"


def test_the_saved_conversation_is_trimmed_to_the_newest_messages_starting_at_a_user_message(
    tmp_path,
):
    procedure_path = write_procedure(tmp_path, REMEMBERING_PROCEDURE)
    host = ShortRunHost(
        procedure_path,
        FileStorage(storage_dir=str(tmp_path)),
        mock_all_agents=True,
        saved_history_message_limit=3,
    )
    for text in ["one", "two", "three", "four"]:
        host.handle("desk", {"text": text})
    saved = json.loads((tmp_path / "desk.json").read_text())["agent_histories"]["desk"]
    assert [m["content"] for m in saved if m["role"] == "user"] == ["four"]
    assert saved[0]["role"] == "user"


def test_trim_saved_messages_leaves_short_histories_alone_and_never_starts_with_a_tool_reply():
    messages = [
        {"role": "user", "content": "a"},
        {"role": "assistant", "content": "b"},
        {"role": "tool", "content": "c"},
        {"role": "assistant", "content": "d"},
    ]
    assert trim_saved_messages(messages, 10) == messages
    assert trim_saved_messages(messages, 2) == []


def test_sessions_do_not_share_state_or_conversation(tmp_path):
    procedure_path = write_procedure(tmp_path, REMEMBERING_PROCEDURE)
    host = ShortRunHost(
        procedure_path, FileStorage(storage_dir=str(tmp_path)), mock_all_agents=True
    )
    host.handle("alpha", {"text": "a1"})
    host.handle("alpha", {"text": "a2"})
    outcome = host.handle("beta", {"text": "b1"})
    assert outcome.result["runs"] == 1


def test_a_failed_run_leaves_no_checkpoints_and_the_next_run_starts_fresh(tmp_path):
    procedure_path = write_procedure(tmp_path, FAILING_PROCEDURE)
    host = ShortRunHost(procedure_path, FileStorage(storage_dir=str(tmp_path)))
    first = host.handle("desk", {})
    second = host.handle("desk", {})
    assert not first.completed and not second.completed
    saved = json.loads((tmp_path / "desk.json").read_text())
    assert saved["execution_log"] == []
    assert saved["status"] == "FAILED"


def test_a_paused_run_keeps_its_checkpoints_until_it_finishes(tmp_path):
    procedure_path = write_procedure(tmp_path, CHECKPOINTING_PROCEDURE)
    host = ShortRunHost(procedure_path, FileStorage(storage_dir=str(tmp_path)))
    paused = host.handle("desk", {"resume_at": "2999-01-01T00:00:00Z", "wait": True})
    assert paused.status == "WAITING_FOR_TIME"
    saved = json.loads((tmp_path / "desk.json").read_text())
    assert saved["status"] == "WAITING_FOR_TIME"


def test_state_written_by_a_run_reaches_the_table_and_a_new_process_sees_it():
    table = FakeSessionTable()
    procedure_directory = Path(__import__("tempfile").mkdtemp())
    procedure_path = write_procedure(procedure_directory, REMEMBERING_PROCEDURE)
    first_process = ShortRunHost(
        procedure_path, DynamoDbSessionStorage(table), mock_all_agents=True
    )
    first_process.handle("desk", {"text": "hello"})
    second_process = ShortRunHost(
        procedure_path, DynamoDbSessionStorage(table), mock_all_agents=True
    )
    outcome = second_process.handle("desk", {"text": "again"})
    assert outcome.result["runs"] == 2
    stored_document = json.loads(table.items[("session#desk", "metadata")]["document_json"])
    assert [
        m["content"] for m in stored_document["agent_histories"]["desk"] if m["role"] == "user"
    ] == [
        "hello",
        "again",
    ]


def test_the_support_agent_example_ignores_a_redelivered_event_and_raises_the_alarm_once(tmp_path):
    host = ShortRunHost(
        SUPPORT_AGENT_PATH, FileStorage(storage_dir=str(tmp_path)), mock_all_agents=True
    )
    assert host.handle("desk", email("m-1", 1700000000)).result["action"] == "replied"
    assert host.handle("desk", email("m-1", 1700000050)).result["action"] == "duplicate"
    assert host.handle("desk", {"kind": "tick", "now_epoch": 1700000600}).result["action"] == "idle"
    assert (
        host.handle("desk", {"kind": "tick", "now_epoch": 1700003600}).result["action"] == "alarm"
    )
    assert host.handle("desk", {"kind": "tick", "now_epoch": 1700003700}).result["action"] == "idle"


def test_the_file_lock_lets_one_event_run_at_a_time(tmp_path):
    lock = FileSessionLock(tmp_path / "locks")
    concurrently_inside = []
    maximum_inside = []

    def work():
        with lock.hold("desk"):
            concurrently_inside.append(1)
            maximum_inside.append(len(concurrently_inside))
            time.sleep(0.05)
            concurrently_inside.pop()

    threads = [threading.Thread(target=work) for _ in range(4)]
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]
    assert max(maximum_inside) == 1


def test_the_table_lock_refuses_a_second_holder_then_lets_it_in_after_release():
    table = FakeSessionTable()
    now = [1000.0]
    lock = DynamoDbSessionLock(
        table,
        lease_seconds=60,
        maximum_wait_seconds=5,
        clock=lambda: now[0],
        sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
    )
    with lock.hold("desk", holder_id="first"):
        with pytest.raises(SessionLockTimeout):
            with lock.hold("desk", holder_id="second"):
                pass
    with lock.hold("desk", holder_id="third"):
        pass


def test_the_table_lock_takes_over_a_lease_whose_holder_died():
    table = FakeSessionTable()
    now = [1000.0]
    lock = DynamoDbSessionLock(
        table, lease_seconds=60, maximum_wait_seconds=5, clock=lambda: now[0]
    )
    table.put_item(
        Item={
            "inbox_id": "session-lock#desk",
            "record_key": "lease",
            "holder_id": "dead",
            "lease_deadline": 1010,
        }
    )
    now[0] = 1100.0
    with lock.hold("desk", holder_id="alive"):
        assert table.items[("session-lock#desk", "lease")]["holder_id"] == "alive"


POLICY_PROCEDURE = """
local done = require("tactus.tools.done")
refund = Tool {
    description = "Refund an order",
    input = { order_id = field.string{required = true} },
    function(arguments) return "refunded " .. arguments.order_id end
}
Mocks { desk = { tool_calls = {{tool = "refund", args = {order_id = "A100"}}, {tool = "done", args = {reason = "ok"}}}, message = "done" } }
desk = Agent { provider = "openai", model = "gpt-6-luna", system_prompt = "x", tools = { refund, done } }
Policy([[
@id("baseline")
permit (principal, action, resource);
@id("once_per_order")
forbid (principal, action == Tactus::Action::"refund", resource)
when temporal {
    formerly within 24h Tactus::Action::"refund"::response{ input.order_id: context.input.order_id }
};
]])
Procedure {
    function(input)
        desk({message = "refund A100"})
        return { finished = true }
    end
}
"""


def test_policy_history_from_one_run_governs_the_next_run_of_the_session(tmp_path):
    procedure_path = write_procedure(tmp_path, POLICY_PROCEDURE)
    for _ in range(2):
        host = ShortRunHost(
            procedure_path, FileStorage(storage_dir=str(tmp_path)), mock_all_agents=True
        )
        assert host.handle("desk", {}).completed
    policy_events = FileStorage(storage_dir=str(tmp_path)).load_policy_events("desk")
    refund_verdicts = [
        event["verdicts_by_layer"]["author"]
        for event in policy_events
        if event.get("action_name") == "refund" and event.get("kind") == "request"
    ]
    assert refund_verdicts == ["allow", "deny"]


POLICED_PROCEDURE = """
Policy([[
@id("baseline")
permit (principal, action, resource);
%s
]])

Procedure {
    function(input)
        State.increment("runs")
        return { runs = State.get("runs") }
    end
}
"""


def test_a_policy_changed_between_finished_runs_applies_to_the_next_run(tmp_path):
    procedure_path = write_procedure(tmp_path, POLICED_PROCEDURE % "")
    first = ShortRunHost(procedure_path, FileStorage(storage_dir=str(tmp_path))).handle("desk", {})
    assert first.completed
    procedure_path.write_text(
        POLICED_PROCEDURE
        % '@id("no_file_writes")\nforbid (principal, action == Tactus::Action::"file.write", resource);'
    )
    second = ShortRunHost(procedure_path, FileStorage(storage_dir=str(tmp_path))).handle("desk", {})
    assert second.completed, second
    assert second.result["runs"] == 2


def test_a_policy_changed_while_a_short_run_is_paused_is_still_refused(tmp_path):
    procedure_path = write_procedure(
        tmp_path,
        (POLICED_PROCEDURE % "").replace(
            'State.increment("runs")',
            'State.increment("runs")\n        Procedure.defer({key = "k", resume_at = "2999-01-01T00:00:00Z", reason = "wait"})',
        ),
    )
    paused = ShortRunHost(procedure_path, FileStorage(storage_dir=str(tmp_path))).handle("desk", {})
    assert paused.status == "WAITING_FOR_TIME"
    procedure_path.write_text(
        procedure_path.read_text().replace(
            "permit (principal, action, resource);",
            'permit (principal, action, resource);\n@id("extra")\nforbid (principal, action == Tactus::Action::"file.write", resource);',
        )
    )
    resumed = ShortRunHost(procedure_path, FileStorage(storage_dir=str(tmp_path))).handle(
        "desk", {}
    )
    assert not resumed.completed


def test_a_policy_change_between_short_runs_is_reported_once_and_as_between_runs(tmp_path, caplog):
    import logging

    caplog.set_level(logging.WARNING, logger="tactus.policy")
    procedure_path = write_procedure(tmp_path, POLICED_PROCEDURE % "")
    assert (
        ShortRunHost(procedure_path, FileStorage(storage_dir=str(tmp_path)))
        .handle("desk", {})
        .completed
    )
    procedure_path.write_text(
        POLICED_PROCEDURE
        % '@id("no_file_writes")\nforbid (principal, action == Tactus::Action::"file.write", resource);'
    )
    caplog.clear()
    assert (
        ShortRunHost(procedure_path, FileStorage(storage_dir=str(tmp_path)))
        .handle("desk", {})
        .completed
    )
    first_warnings = [r.getMessage() for r in caplog.records if "Policy warning" in r.getMessage()]
    assert first_warnings and all("since this session's last run" in w for w in first_warnings)
    assert not any("paused" in w for w in first_warnings)
    caplog.clear()
    assert (
        ShortRunHost(procedure_path, FileStorage(storage_dir=str(tmp_path)))
        .handle("desk", {})
        .completed
    )
    assert not [r for r in caplog.records if "Policy warning" in r.getMessage()]


def test_lua_tool_results_that_are_tables_are_saved_in_history_as_json_not_as_addresses(tmp_path):
    from lupa import LuaRuntime

    from tactus.adapters.lua_tools import lua_tool_result_as_text

    lua_table = LuaRuntime().eval('{status = "completed", reason = "Your refund is on its way."}')
    assert json.loads(lua_tool_result_as_text(lua_table)) == {
        "status": "completed",
        "reason": "Your refund is on its way.",
    }
    assert lua_tool_result_as_text("plain text") == "plain text"
    assert lua_tool_result_as_text(None) == ""


def test_a_tool_call_recorded_by_the_tool_adapter_and_then_by_the_agent_counts_once():
    from tactus.primitives.tool import ToolPrimitive

    tool_primitive = ToolPrimitive()
    tool_primitive.record_call_from_tool_adapter("done", {"reason": "ok"}, "{}")
    tool_primitive.record_call("done", {"reason": "ok"}, {"status": "completed"}, agent_name="desk")
    tool_primitive.record_call("done", {"reason": "ok"}, {"status": "completed"}, agent_name="desk")
    assert [call.name for call in tool_primitive.get_all_calls()] == ["done", "done"]


UNPOLICED_PROCEDURE = """
Procedure {
    function(input)
        State.increment("runs")
        return { runs = State.get("runs") }
    end
}
"""


def test_a_session_that_gains_its_first_policy_warns_that_earlier_runs_are_not_in_the_history(
    tmp_path, caplog
):
    import logging

    caplog.set_level(logging.WARNING, logger="tactus.policy")
    procedure_path = write_procedure(tmp_path, UNPOLICED_PROCEDURE)
    assert (
        ShortRunHost(procedure_path, FileStorage(storage_dir=str(tmp_path)))
        .handle("desk", {})
        .completed
    )
    procedure_path.write_text(POLICED_PROCEDURE % "")
    caplog.clear()
    assert (
        ShortRunHost(procedure_path, FileStorage(storage_dir=str(tmp_path)))
        .handle("desk", {})
        .completed
    )
    assert any("earlier runs ran without a policy" in r.getMessage() for r in caplog.records)
    caplog.clear()
    assert (
        ShortRunHost(procedure_path, FileStorage(storage_dir=str(tmp_path)))
        .handle("desk", {})
        .completed
    )
    assert not any("earlier runs ran without a policy" in r.getMessage() for r in caplog.records)


def test_a_new_session_with_a_policy_gives_no_such_warning(tmp_path, caplog):
    import logging

    caplog.set_level(logging.WARNING, logger="tactus.policy")
    procedure_path = write_procedure(tmp_path, POLICED_PROCEDURE % "")
    assert (
        ShortRunHost(procedure_path, FileStorage(storage_dir=str(tmp_path)))
        .handle("desk", {})
        .completed
    )
    assert not any("earlier runs ran without a policy" in r.getMessage() for r in caplog.records)


def test_a_denied_request_in_the_saved_history_names_the_rule_that_denied_it(tmp_path):
    import json

    procedure_path = write_procedure(
        tmp_path,
        (
            POLICED_PROCEDURE
            % '@id("no_file_writes")\nforbid (principal, action == Tactus::Action::"file.write", resource);'
        ).replace(
            'State.increment("runs")',
            'State.increment("runs")\n        pcall(function() File.write("x.txt", "x") end)',
        ),
    )
    storage = FileStorage(storage_dir=str(tmp_path))
    assert ShortRunHost(procedure_path, storage).handle("desk", {}).completed
    saved = json.dumps(storage.load_policy_events("desk"))
    assert '"deciding_rules_by_layer": {"author": ["no_file_writes"]}' in saved
