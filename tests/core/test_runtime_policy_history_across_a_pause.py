import logging
import textwrap
from datetime import datetime, timezone

import pytest

from tactus.adapters.file_storage import FileStorage
from tactus.adapters.memory import MemoryStorage
from tactus.core.exceptions import ProcedureWaitingForHuman
from tactus.core.mocking import MockManager, set_current_mock_manager
from tactus.core.runtime import TactusRuntime
from tactus.protocols.models import HITLResponse

SECRETARY_AGENT = textwrap.dedent("""
    local done = require("tactus.tools.done")

    secretary = Agent {
        provider = "openai",
        model = "gpt-4o-mini",
        system_prompt = "Send the emails with send_email, then call done.",
        tools = { done },
        inline_tools = {
            {
                name = "send_email",
                description = "Send an email",
                input = {
                    to = field.string{required = true},
                    body = field.string{required = true}
                },
                handler = function(arguments)
                    return "sent to " .. arguments.to
                end
            },
        }
    }
    """)

THREE_EMAILS_PER_DAY_POLICY = textwrap.dedent("""
    Policy([[
    @id("baseline")
    permit (principal, action, resource);

    @id("three_emails_per_day")
    forbid (principal, action == Tactus::Action::"send_email", resource)
    when temporal {
        3 <= count for (t: Timepoint). where (
            formerly within 24h (Tactus::Action::"send_email"::response{ input.to: _ } && tp(t))
        )
    };
    ]])
    """)

PAUSING_PROCEDURE_BODY = textwrap.dedent("""
    Procedure {
        output = { approved = field.boolean{required = true} },
        function(input)
            secretary({message = "Send the first two emails."})
            local approved = Human.approve("Send the remaining emails?")
            if approved then
                secretary({message = "Send the remaining emails."})
            end
            return { approved = approved }
        end
    }
    """)

PAUSING_PROCEDURE = SECRETARY_AGENT + THREE_EMAILS_PER_DAY_POLICY + PAUSING_PROCEDURE_BODY


class HumanWhoAnswersOnlyAfterResuming:
    def __init__(self, answers_now: bool):
        self.answers_now = answers_now
        self.requests_asked = 0

    def request_interaction(self, procedure_id, request, execution_context=None):
        self.requests_asked += 1
        if not self.answers_now:
            raise ProcedureWaitingForHuman(procedure_id, "approval-1")
        return HITLResponse(value=True, responded_at=datetime.now(timezone.utc), timed_out=False)


def email_turn(*recipients):
    return {
        "message": "Sent.",
        "tool_calls": [
            *[
                {"tool": "send_email", "args": {"to": recipient, "body": "Hi"}}
                for recipient in recipients
            ],
            {"tool": "done", "args": {"reason": "Sent"}},
        ],
    }


def mocked_runtime(procedure_file, storage_backend, hitl_handler, agent_turns, **options):
    runtime = TactusRuntime(
        procedure_id="test_policy_history_across_a_pause",
        storage_backend=storage_backend,
        hitl_handler=hitl_handler,
        source_file_path=str(procedure_file),
        **options,
    )
    runtime.mock_manager = MockManager()
    set_current_mock_manager(runtime.mock_manager)
    runtime.mock_all_agents = True
    runtime.external_agent_mocks = {"secretary": agent_turns}
    return runtime


async def run_until_paused_then_resume(
    tmp_path,
    storage_backend,
    *,
    procedure_source=PAUSING_PROCEDURE,
    resumed_procedure_source=None,
    **resume_options,
):
    procedure_file = tmp_path / "procedure.tac"
    procedure_file.write_text(procedure_source)
    first_runtime = mocked_runtime(
        procedure_file,
        storage_backend,
        HumanWhoAnswersOnlyAfterResuming(answers_now=False),
        [email_turn("a@example.com", "b@example.com")],
    )
    first_result = await first_runtime.execute(procedure_source, format="lua")
    resumed_procedure_source = resumed_procedure_source or procedure_source
    procedure_file.write_text(resumed_procedure_source)
    resuming_human = HumanWhoAnswersOnlyAfterResuming(answers_now=True)
    resumed_runtime = mocked_runtime(
        procedure_file,
        storage_backend,
        resuming_human,
        [email_turn("c@example.com", "d@example.com")],
        **resume_options,
    )
    resumed_result = await resumed_runtime.execute(resumed_procedure_source, format="lua")
    return first_result, resumed_runtime, resumed_result, resuming_human


def send_email_verdicts(runtime):
    return [
        decision.verdict
        for decision in runtime.policy_decision_point.decision_history
        if decision.action_name == "send_email"
    ]


@pytest.fixture(autouse=True)
def mock_mode(monkeypatch):
    monkeypatch.setenv("TACTUS_MOCK_MODE", "1")


@pytest.mark.asyncio
@pytest.mark.parametrize("storage_kind", ["memory", "file"])
async def test_rate_limit_counts_emails_sent_before_the_pause(tmp_path, storage_kind):
    storage_backend = (
        MemoryStorage() if storage_kind == "memory" else FileStorage(str(tmp_path / "storage"))
    )
    first_result, resumed_runtime, resumed_result, resuming_human = (
        await run_until_paused_then_resume(tmp_path, storage_backend)
    )
    assert first_result["status"] == "WAITING_FOR_HUMAN"
    assert resumed_result["success"] is True, resumed_result
    assert resuming_human.requests_asked == 1
    assert send_email_verdicts(resumed_runtime) == ["allow", "deny"]
    third_email_denial = resumed_runtime.policy_decision_point.decision_history[-2]
    assert third_email_denial.deciding_rule_identifiers == ("three_emails_per_day",)


@pytest.mark.asyncio
async def test_replayed_steps_add_nothing_to_the_saved_history(tmp_path):
    storage_backend = MemoryStorage()
    await run_until_paused_then_resume(tmp_path, storage_backend)
    saved_records = storage_backend.load_policy_events("test_policy_history_across_a_pause")
    saved_events = [
        (record["action_name"], record["kind"])
        for record in saved_records
        if record["record_type"] == "policy_event"
    ]
    assert saved_events.count(("human.approve", "request")) == 1
    assert saved_events.count(("human.approve", "response")) == 1
    assert saved_events.count(("send_email", "request")) == 4
    assert saved_events.count(("send_email", "response")) == 3
    assert saved_events.count(("model.call", "request")) == 2


@pytest.mark.asyncio
async def test_a_changed_policy_refuses_to_resume(tmp_path):
    storage_backend = MemoryStorage()
    changed_procedure = PAUSING_PROCEDURE.replace("3 <= count", "5 <= count")
    _, _, resumed_result, resuming_human = await run_until_paused_then_resume(
        tmp_path, storage_backend, resumed_procedure_source=changed_procedure
    )
    assert resumed_result["success"] is False
    assert "The author policy changed while this run was paused." in resumed_result["error"]
    assert "--accept-changed-policy" in resumed_result["error"]
    assert resuming_human.requests_asked == 0


@pytest.mark.asyncio
async def test_accepting_a_changed_policy_warns_about_recorded_decisions(tmp_path, caplog):
    storage_backend = MemoryStorage()
    changed_procedure = PAUSING_PROCEDURE.replace("3 <= count", "1 <= count")
    with caplog.at_level(logging.WARNING):
        _, resumed_runtime, resumed_result, _ = await run_until_paused_then_resume(
            tmp_path,
            storage_backend,
            resumed_procedure_source=changed_procedure,
            accept_changed_policy=True,
        )
    assert resumed_result["success"] is True, resumed_result
    assert send_email_verdicts(resumed_runtime) == ["deny", "deny"]
    assert "author: send_email was recorded as allow but the policy now says deny" in caplog.text


@pytest.mark.asyncio
async def test_a_new_run_starts_with_an_empty_history(tmp_path):
    storage_backend = MemoryStorage()
    await run_until_paused_then_resume(tmp_path, storage_backend)
    procedure_file = tmp_path / "procedure.tac"
    fresh_runtime = mocked_runtime(
        procedure_file,
        storage_backend,
        HumanWhoAnswersOnlyAfterResuming(answers_now=True),
        [email_turn("a@example.com", "b@example.com"), email_turn("c@example.com")],
        run_id="a-new-run",
    )
    fresh_result = await fresh_runtime.execute(PAUSING_PROCEDURE, format="lua")
    assert fresh_result["success"] is True, fresh_result
    assert send_email_verdicts(fresh_runtime) == ["allow", "allow", "allow"]


class StorageWithoutPolicyHistory(MemoryStorage):
    append_policy_event = None
    load_policy_events = None


@pytest.mark.asyncio
async def test_a_storage_backend_without_policy_history_cannot_run_a_policy(tmp_path):
    procedure_file = tmp_path / "procedure.tac"
    procedure_file.write_text(PAUSING_PROCEDURE)
    runtime = mocked_runtime(
        procedure_file,
        StorageWithoutPolicyHistory(),
        HumanWhoAnswersOnlyAfterResuming(answers_now=True),
        [email_turn("a@example.com")],
    )
    execution_result = await runtime.execute(PAUSING_PROCEDURE, format="lua")
    assert execution_result["success"] is False
    assert (
        "the storage backend StorageWithoutPolicyHistory cannot keep a policy history"
        in execution_result["error"]
    )


@pytest.mark.asyncio
async def test_a_procedure_without_a_policy_runs_on_any_storage_backend(tmp_path):
    procedure_source = SECRETARY_AGENT + PAUSING_PROCEDURE_BODY
    procedure_file = tmp_path / "procedure.tac"
    procedure_file.write_text(procedure_source)
    runtime = mocked_runtime(
        procedure_file,
        StorageWithoutPolicyHistory(),
        HumanWhoAnswersOnlyAfterResuming(answers_now=True),
        [email_turn("a@example.com"), email_turn("b@example.com")],
    )
    execution_result = await runtime.execute(procedure_source, format="lua")
    assert execution_result["success"] is True, execution_result
