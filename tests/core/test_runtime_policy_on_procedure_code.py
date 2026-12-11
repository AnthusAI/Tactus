import textwrap
import types

import pytest

from tactus.adapters.memory import MemoryStorage
from tactus.core.mocking import MockManager, set_current_mock_manager
from tactus.core.runtime import TactusRuntime
from tactus.testing.mock_hitl import MockHITLHandler


@pytest.fixture(autouse=True)
def mock_mode(monkeypatch):
    monkeypatch.setenv("TACTUS_MOCK_MODE", "1")


async def run_procedure(tmp_path, procedure_source, *, operator_policy=None, python_modules=()):
    procedure_file = tmp_path / "procedure.tac"
    procedure_file.write_text(procedure_source)
    operator_policy_file = None
    if operator_policy is not None:
        operator_policy_file = tmp_path / "operator.dw"
        operator_policy_file.write_text(operator_policy)
    runtime = TactusRuntime(
        procedure_id="test_policy_on_procedure_code",
        storage_backend=MemoryStorage(),
        hitl_handler=MockHITLHandler(),
        source_file_path=str(procedure_file),
        operator_policy_file=operator_policy_file,
    )
    for module_name, module in python_modules:
        runtime.register_python_module(module_name, module)
    runtime.mock_manager = MockManager()
    set_current_mock_manager(runtime.mock_manager)
    runtime.mock_all_agents = True
    execution_result = await runtime.execute(procedure_source, format="lua")
    return runtime, execution_result


def decisions_for(runtime, action_name):
    return [
        decision
        for decision in runtime.policy_decision_point.decision_history
        if decision.action_name == action_name
    ]


def procedure_returning(policy_text, body, output_fields):
    output_declarations = ", ".join(
        f"{field_name} = field.string{{required = true}}" for field_name in output_fields
    )
    return (
        f"Policy([[\n{policy_text}\n]])\n\n"
        "Procedure {\n"
        f"    output = {{ {output_declarations} }},\n"
        "    function(input)\n"
        f"{textwrap.indent(textwrap.dedent(body), '        ')}\n"
        "    end\n"
        "}\n"
    )


BASELINE = '@id("baseline")\npermit (principal, action, resource);'


@pytest.mark.asyncio
async def test_tactus_io_reads_and_writes_are_file_actions(tmp_path):
    (tmp_path / "notes.txt").write_text("hello")
    procedure_source = procedure_returning(
        BASELINE + """
@id("no_writes_outside_reports")
forbid (principal, action == Tactus::Action::"file.write", resource)
unless { context.input.path like "reports/*" };
""",
        """
        local file = require("tactus.io.file")
        local notes = file.read("notes.txt")
        local refused, failure = pcall(function() file.write("notes-copy.txt", notes) end)
        return { notes = notes, failure = tostring(failure) }
        """,
        ["notes", "failure"],
    )
    runtime, execution_result = await run_procedure(tmp_path, procedure_source)
    assert execution_result["success"] is True, execution_result
    assert execution_result["result"]["notes"] == "hello"
    assert "no_writes_outside_reports" in execution_result["result"]["failure"]
    assert [decision.verdict for decision in decisions_for(runtime, "file.read")] == ["allow"]
    assert not (tmp_path / "notes-copy.txt").exists()


@pytest.mark.asyncio
async def test_a_path_that_climbs_out_of_the_allowed_folder_is_refused(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "reports").mkdir()
    procedure_source = procedure_returning(
        BASELINE + """
@id("reports_folder_only")
forbid (principal, action == Tactus::Action::"file.write", resource)
unless { context.input.path like "reports/*" };
""",
        """
        local file = require("tactus.io.file")
        local library_refused, library_failure = pcall(function()
            file.write("reports/../stray-from-library.txt", "text")
        end)
        local primitive_refused, primitive_failure = pcall(function()
            File.write("reports/../stray-from-primitive.txt", "text")
        end)
        File.write("reports/./kept.txt", "text")
        return { library = tostring(library_failure), primitive = tostring(primitive_failure) }
        """,
        ["library", "primitive"],
    )
    runtime, execution_result = await run_procedure(tmp_path, procedure_source)
    assert execution_result["success"] is True, execution_result
    assert "reports_folder_only" in execution_result["result"]["library"]
    assert "reports_folder_only" in execution_result["result"]["primitive"]
    assert not (tmp_path / "stray-from-library.txt").exists()
    assert not (tmp_path / "stray-from-primitive.txt").exists()
    assert (tmp_path / "reports" / "kept.txt").exists()
    assert [decision.verdict for decision in decisions_for(runtime, "file.write")] == [
        "deny",
        "deny",
        "allow",
    ]


@pytest.mark.asyncio
async def test_host_module_calls_are_host_actions_named_by_dotted_path(tmp_path):
    score_module = types.SimpleNamespace(info=lambda: "score info", delete=lambda: "deleted")
    procedure_source = procedure_returning(
        BASELINE + """
@id("read_only_host")
forbid (principal, action == Tactus::Action::"host.call", resource)
unless { context.input.name like "primus.score.info" };
""",
        """
        local score = require("primus.score")
        local refused, failure = pcall(function() return score.delete() end)
        return { info = score.info(), failure = tostring(failure) }
        """,
        ["info", "failure"],
    )
    runtime, execution_result = await run_procedure(
        tmp_path, procedure_source, python_modules=[("primus.score", score_module)]
    )
    assert execution_result["success"] is True, execution_result
    assert execution_result["result"]["info"] == "score info"
    assert "read_only_host" in execution_result["result"]["failure"]
    assert [decision.verdict for decision in decisions_for(runtime, "host.call")] == [
        "deny",
        "allow",
    ]


@pytest.mark.asyncio
async def test_web_searches_are_decided_before_the_provider_is_contacted(tmp_path):
    procedure_source = procedure_returning(
        BASELINE + """
@id("no_web")
forbid (principal, action in Tactus::Action::"Web", resource);
""",
        """
        local web = require("tactus.web.impl")
        local refused, failure = pcall(function() return web.search({query = "tactus"}) end)
        return { failure = tostring(failure) }
        """,
        ["failure"],
    )
    runtime, execution_result = await run_procedure(tmp_path, procedure_source)
    assert execution_result["success"] is True, execution_result
    assert "no_web" in execution_result["result"]["failure"]
    web_search_decision = decisions_for(runtime, "web.search")[0]
    assert web_search_decision.verdict == "deny"


CLI_TOOL_PROCEDURE_BODY = """
local succeeded, outcome = pcall(function() return say({text = "hi"}) end)
return { outcome = tostring(outcome) }
"""


def cli_tool_procedure(author_policy):
    return 'say = Tool { use = "cli.echo", description = "Echo text" }\n\n' + procedure_returning(
        author_policy, CLI_TOOL_PROCEDURE_BODY, ["outcome"]
    )


@pytest.mark.asyncio
async def test_a_program_tool_needs_the_operators_permit(tmp_path):
    runtime, execution_result = await run_procedure(tmp_path, cli_tool_procedure(BASELINE))
    assert execution_result["success"] is True, execution_result
    assert (
        'operator: no operator policy permits Tactus::Action::"say", which runs a program'
        in execution_result["result"]["outcome"]
    )


@pytest.mark.asyncio
async def test_an_operator_permit_lets_a_program_tool_run(tmp_path):
    runtime, execution_result = await run_procedure(
        tmp_path,
        cli_tool_procedure(BASELINE),
        operator_policy='@id("allow_programs")\npermit (principal, action in Tactus::Action::"Command", resource);',
    )
    assert execution_result["success"] is True, execution_result
    assert "Denied by policy" not in execution_result["result"]["outcome"]
    assert [decision.verdict for decision in decisions_for(runtime, "say")] == ["allow"]
