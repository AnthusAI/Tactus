import logging
import sys
import textwrap

import pytest

from tactus.adapters.memory import MemoryStorage
from tactus.core.mocking import MockManager, set_current_mock_manager
from tactus.core.runtime import TactusRuntime
from tactus.testing.mock_hitl import MockHITLHandler

MAILER_AGENT = textwrap.dedent("""
    local done = require("tactus.tools.done")

    secretary = Agent {
        provider = "openai",
        model = "MODEL_PLACEHOLDER",
        system_prompt = "Send the email with send_email, then call done.",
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

APPROVE_THEN_EMAIL_PROCEDURE = MAILER_AGENT + textwrap.dedent("""
    Policy([[
    @id("baseline")
    permit (principal, action, resource);

    @id("approved_models_only")
    @description("Only gpt-4o-mini is approved for this procedure")
    forbid (principal, action == Tactus::Action::"model.call", resource)
    unless { context.input.model like "gpt-4o-mini*" };

    @id("approve_before_email")
    @description("Email needs a person's approval in the last hour")
    forbid (principal, action == Tactus::Action::"send_email", resource)
    unless temporal {
        formerly within 1h Tactus::Action::"human.approve"::response{ output.approved: true }
    };
    ]])

    Procedure {
        output = { approved = field.boolean{required = true} },
        function(input)
            local approved = Human.approve("Send the email?")
            secretary({message = "Send the email now."})
            return { approved = approved }
        end
    }
    """)


class RecordingLogHandler:
    def __init__(self):
        self.recorded_events = []

    def log(self, event):
        self.recorded_events.append(event)


def mocked_runtime(procedure_file, *, hitl_handler=None, mcp_servers=None, agent_mocks=None):
    runtime = TactusRuntime(
        procedure_id="test_policy_on_every_action",
        storage_backend=MemoryStorage(),
        hitl_handler=hitl_handler or MockHITLHandler(),
        log_handler=RecordingLogHandler(),
        source_file_path=str(procedure_file),
        mcp_servers=mcp_servers,
    )
    runtime.mock_manager = MockManager()
    set_current_mock_manager(runtime.mock_manager)
    runtime.mock_all_agents = True
    runtime.external_agent_mocks = agent_mocks or {}
    create_sub_procedure_runtime = runtime._create_runtime_for_procedure

    def create_mocked_sub_procedure_runtime(procedure_name, params):
        sub_procedure_runtime = create_sub_procedure_runtime(procedure_name, params)
        sub_procedure_runtime.mock_manager = runtime.mock_manager
        sub_procedure_runtime.mock_all_agents = True
        sub_procedure_runtime.external_agent_mocks = runtime.external_agent_mocks
        return sub_procedure_runtime

    runtime._create_runtime_for_procedure = create_mocked_sub_procedure_runtime
    return runtime


async def run_procedure(tmp_path, procedure_source, **runtime_options):
    procedure_file = tmp_path / "procedure.tac"
    procedure_file.write_text(procedure_source)
    runtime = mocked_runtime(procedure_file, **runtime_options)
    execution_result = await runtime.execute(procedure_source, format="lua")
    return runtime, execution_result


def email_turn():
    return [
        {
            "message": "Sent.",
            "tool_calls": [
                {"tool": "send_email", "args": {"to": "ryan@example.com", "body": "Hi"}},
                {"tool": "done", "args": {"reason": "Sent"}},
            ],
        }
    ]


def decisions_for(runtime, action_name):
    return [
        decision
        for decision in runtime.policy_decision_point.decision_history
        if decision.action_name == action_name
    ]


@pytest.fixture(autouse=True)
def mock_mode(monkeypatch):
    monkeypatch.setenv("TACTUS_MOCK_MODE", "1")


@pytest.mark.asyncio
async def test_approval_unlocks_email_and_is_recorded_with_its_answer(tmp_path):
    runtime, execution_result = await run_procedure(
        tmp_path,
        APPROVE_THEN_EMAIL_PROCEDURE.replace("MODEL_PLACEHOLDER", "gpt-4o-mini"),
        agent_mocks={"secretary": email_turn()},
    )

    assert execution_result["success"], execution_result.get("error")
    assert [decision.verdict for decision in decisions_for(runtime, "send_email")] == ["allow"]
    assert [decision.verdict for decision in decisions_for(runtime, "human.approve")] == ["allow"]
    assert [decision.verdict for decision in decisions_for(runtime, "model.call")] == ["allow"]


@pytest.mark.asyncio
async def test_rejected_approval_does_not_unlock_email(tmp_path):
    rejecting_hitl_handler = MockHITLHandler({"_type_approval": False})
    runtime, execution_result = await run_procedure(
        tmp_path,
        APPROVE_THEN_EMAIL_PROCEDURE.replace("MODEL_PLACEHOLDER", "gpt-4o-mini"),
        hitl_handler=rejecting_hitl_handler,
        agent_mocks={"secretary": email_turn()},
    )

    assert execution_result["success"], execution_result.get("error")
    email_decisions = decisions_for(runtime, "send_email")
    assert [decision.verdict for decision in email_decisions] == ["deny"]
    assert email_decisions[0].denial_message() == (
        "Denied by policy (author: approve_before_email: "
        "Email needs a person's approval in the last hour)"
    )
    assert not runtime.tool_primitive.called("send_email")


@pytest.mark.asyncio
async def test_model_call_is_denied_before_the_provider_and_the_run_fails(tmp_path):
    runtime, execution_result = await run_procedure(
        tmp_path,
        APPROVE_THEN_EMAIL_PROCEDURE.replace("MODEL_PLACEHOLDER", "gpt-4o"),
        agent_mocks={"secretary": email_turn()},
    )

    assert not execution_result["success"]
    assert (
        "Denied by policy (author: approved_models_only: "
        "Only gpt-4o-mini is approved for this procedure)"
    ) in execution_result["error"]
    assert decisions_for(runtime, "send_email") == []
    assert not runtime.tool_primitive.called("send_email")


@pytest.mark.asyncio
async def test_human_interaction_denial_can_be_caught_with_pcall(tmp_path):
    procedure_source = textwrap.dedent("""
        Policy([[
        @id("baseline")
        permit (principal, action, resource);

        @id("no_escalations")
        forbid (principal, action == Tactus::Action::"human.escalate", resource);
        ]])

        Procedure {
            output = { caught = field.string{required = true} },
            function(input)
                local succeeded, failure = pcall(function()
                    Human.escalate({message = "Help"})
                end)
                return { caught = tostring(failure) }
            end
        }
        """)
    hitl_handler = MockHITLHandler()
    runtime, execution_result = await run_procedure(
        tmp_path, procedure_source, hitl_handler=hitl_handler
    )

    assert execution_result["success"], execution_result.get("error")
    assert "Denied by policy (author: no_escalations)" in execution_result["result"]["caught"]
    assert hitl_handler.requests_received == []


@pytest.mark.asyncio
async def test_sub_procedure_call_can_be_denied(tmp_path):
    (tmp_path / "helper.tac").write_text(
        "Procedure { function(input) return { ran = true } end }\n"
    )
    procedure_source = textwrap.dedent("""
        Policy([[
        @id("baseline")
        permit (principal, action, resource);

        @id("no_helper")
        forbid (principal, action == Tactus::Action::"procedure.call", resource)
        when { context.input.name == "helper" };
        ]])

        Procedure {
            output = { caught = field.string{required = true} },
            function(input)
                local succeeded, failure = pcall(function()
                    return Procedure.run("helper")
                end)
                return { caught = tostring(failure) }
            end
        }
        """)
    runtime, execution_result = await run_procedure(tmp_path, procedure_source)

    assert execution_result["success"], execution_result.get("error")
    assert "Denied by policy (author: no_helper)" in execution_result["result"]["caught"]


SUB_PROCEDURE_MAILER = MAILER_AGENT.replace("MODEL_PLACEHOLDER", "gpt-4o-mini") + textwrap.dedent(
    """
    Policy([[
    @id("baseline")
    permit (principal, action, resource);

    @id("approve_before_email")
    forbid (principal, action == Tactus::Action::"send_email", resource)
    unless temporal {
        formerly within 1h Tactus::Action::"human.approve"::response{ output.approved: true }
    };
    ]])

    Procedure {
        output = { sent = field.boolean{required = true} },
        function(input)
            secretary({message = "Send the email now."})
            return { sent = Tool.called("send_email") }
        end
    }
    """
)


def caller_procedure(caller_policy):
    return textwrap.dedent(f"""
        Policy([[
        {caller_policy}
        ]])

        Procedure {{
            output = {{ sent = field.boolean{{required = true}} }},
            function(input)
                Human.approve("Send the email?")
                local result = Procedure.run("mailer")
                return {{ sent = result.sent }}
            end
        }}
        """)


@pytest.mark.asyncio
async def test_sub_procedure_sees_the_callers_approval_in_its_own_policy(tmp_path):
    (tmp_path / "mailer.tac").write_text(SUB_PROCEDURE_MAILER)
    runtime, execution_result = await run_procedure(
        tmp_path,
        caller_procedure('@id("baseline")\npermit (principal, action, resource);'),
        agent_mocks={"secretary": email_turn()},
    )

    assert execution_result["success"], execution_result.get("error")
    email_decisions = decisions_for(runtime, "send_email")
    assert [decision.verdict for decision in email_decisions] == ["allow"]
    assert {layer_decision.layer for layer_decision in email_decisions[0].layer_decisions} == {
        "author",
        "author (mailer)",
    }


@pytest.mark.asyncio
async def test_callers_policy_also_governs_the_sub_procedures_actions(tmp_path):
    (tmp_path / "mailer.tac").write_text(SUB_PROCEDURE_MAILER)
    caller_policy = textwrap.dedent("""
        @id("baseline")
        permit (principal, action, resource);

        @id("mailer_tools_off")
        forbid (principal, action in Tactus::Action::"Tool", resource)
        when { context.tactus.procedure == "mailer" };
        """)
    runtime, execution_result = await run_procedure(
        tmp_path,
        caller_procedure(caller_policy),
        agent_mocks={"secretary": email_turn()},
    )

    email_decisions = decisions_for(runtime, "send_email")
    assert [decision.verdict for decision in email_decisions] == ["deny"]
    assert email_decisions[0].denial_message() == "Denied by policy (author: mailer_tools_off)"


@pytest.mark.asyncio
async def test_warns_about_actions_no_permit_can_match(tmp_path, caplog):
    procedure_source = APPROVE_THEN_EMAIL_PROCEDURE.replace(
        "MODEL_PLACEHOLDER", "gpt-4o-mini"
    ).replace(
        "permit (principal, action, resource);",
        'permit (principal, action == Tactus::Action::"send_email", resource);',
    )
    with caplog.at_level(logging.WARNING, logger="tactus.policy.runtime_installation"):
        await run_procedure(tmp_path, procedure_source, agent_mocks={"secretary": email_turn()})

    policy_warnings = [
        record.getMessage() for record in caplog.records if "Policy warning" in record.getMessage()
    ]
    assert policy_warnings == [
        '[POLICY] Policy warning: no permit matches Tactus::Action::"done" (agents: secretary)',
        '[POLICY] Policy warning: no permit matches Tactus::Action::"model.call" '
        "(agents: secretary)",
    ]


MCP_NOTES_SERVER = textwrap.dedent("""
    from mcp.server.fastmcp import FastMCP

    server = FastMCP("notes")


    @server.tool()
    def read_note(path: str) -> str:
        return "contents of " + path


    @server.tool()
    def delete_note(path: str) -> str:
        return "deleted " + path


    if __name__ == "__main__":
        server.run()
    """)


@pytest.mark.asyncio
async def test_mcp_tools_are_governed_by_name_and_by_server_group(tmp_path):
    pytest.importorskip("mcp.server.fastmcp")
    pytest.importorskip("pydantic_ai.mcp")
    server_file = tmp_path / "notes_server.py"
    server_file.write_text(MCP_NOTES_SERVER)
    procedure_source = textwrap.dedent("""
        local done = require("tactus.tools.done")

        Toolset "notes_tools" { use = "mcp.notes" }

        librarian = Agent {
            provider = "openai",
            model = "gpt-4o-mini",
            system_prompt = "Read the note, then call done.",
            tools = { "notes_tools", done },
        }

        Policy([[
        @id("baseline")
        permit (principal, action, resource);

        @id("read_only_notes")
        forbid (principal, action in Tactus::Action::"mcp.notes", resource)
        unless { action == Tactus::Action::"notes_read_note" };

        @id("no_private_notes")
        forbid (principal, action == Tactus::Action::"notes_read_note", resource)
        when { context.input.path like "private/*" };
        ]])

        Procedure {
            function(input)
                librarian()
                return {}
            end
        }
        """)
    agent_mocks = {
        "librarian": [
            {
                "message": "Done.",
                "tool_calls": [
                    {"tool": "notes_read_note", "args": {"path": "todo.txt"}},
                    {"tool": "notes_read_note", "args": {"path": "private/diary.txt"}},
                    {"tool": "notes_delete_note", "args": {"path": "todo.txt"}},
                    {"tool": "done", "args": {"reason": "Read"}},
                ],
            }
        ]
    }
    runtime, execution_result = await run_procedure(
        tmp_path,
        procedure_source,
        mcp_servers={"notes": {"command": sys.executable, "args": [str(server_file)]}},
        agent_mocks=agent_mocks,
    )

    assert execution_result["success"], execution_result.get("error")
    read_decisions = decisions_for(runtime, "notes_read_note")
    assert [decision.verdict for decision in read_decisions] == ["allow", "deny"]
    assert read_decisions[1].deciding_rule_identifiers == ("no_private_notes",)
    delete_decisions = decisions_for(runtime, "notes_delete_note")
    assert [decision.verdict for decision in delete_decisions] == ["deny"]
    assert delete_decisions[0].deciding_rule_identifiers == ("read_only_notes",)


@pytest.mark.asyncio
async def test_operator_rule_about_a_tool_only_the_sub_procedure_has_still_applies(tmp_path):
    (tmp_path / "mailer.tac").write_text(SUB_PROCEDURE_MAILER)
    operator_policy = textwrap.dedent("""
        @id("baseline")
        permit (principal, action, resource);

        @id("operator_no_email")
        forbid (principal, action == Tactus::Action::"send_email", resource);
        """)
    procedure_file = tmp_path / "procedure.tac"
    procedure_source = caller_procedure(
        '@id("baseline")\npermit (principal, action, resource);'
    )
    procedure_file.write_text(procedure_source)
    runtime = mocked_runtime(procedure_file, agent_mocks={"secretary": email_turn()})
    runtime.operator_policy_source = operator_policy
    runtime.operator_policy_source_label = "operator.dw"

    await runtime.execute(procedure_source, format="lua")

    email_decisions = decisions_for(runtime, "send_email")
    assert [decision.verdict for decision in email_decisions] == ["deny"]
    assert email_decisions[0].denial_message() == (
        "Denied by policy (operator: operator_no_email)"
    )
