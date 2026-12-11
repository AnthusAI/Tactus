import json
import textwrap
from datetime import datetime, timezone

import dogwood
import pytest
from typer.testing import CliRunner

from tactus.adapters.file_storage import FileStorage
from tactus.core.resume_binding import default_procedure_id_for_file
from tactus.cli.app import app
from tactus.core.mocking import MockManager, set_current_mock_manager
from tactus.core.runtime import TactusRuntime
from tactus.protocols.models import HITLResponse

REFUND_PROCEDURE = textwrap.dedent("""
    local done = require("tactus.tools.done")

    support = Agent {
        provider = "openai",
        model = "gpt-6-luna",
        system_prompt = "Refund orders with refund, then call done.",
        tools = { done },
        inline_tools = {
            {
                name = "refund",
                description = "Refund an order",
                input = {
                    order_id = field.string{required = true},
                    amount = field.number{required = true}
                },
                handler = function(arguments)
                    return "Refunded " .. arguments.amount
                end
            },
        }
    }

    Policy([[
    @id("baseline")
    permit (principal, action, resource);

    @id("one_refund_per_order")
    forbid (principal, action == Tactus::Action::"refund", resource)
    when temporal {
        formerly within 24h Tactus::Action::"refund"::response{ input.order_id: context.input.order_id }
    };
    ]])

    Procedure {
        function(input)
            support({message = "Refund the orders."})
            return {}
        end
    }
    """)

OPERATOR_POLICY = textwrap.dedent("""
    @id("baseline")
    permit (principal, action, resource);

    @id("refund_cap")
    forbid (principal, action == Tactus::Action::"refund", resource)
    when { context.input.amount.greaterThan(decimal("100.0")) };

    @id("no_wire_transfers")
    forbid (principal, action == Tactus::Action::"wire_transfer", resource);
    """)


class ApprovingHuman:
    def request_interaction(self, procedure_id, request, execution_context=None):
        return HITLResponse(value=True, responded_at=datetime.now(timezone.utc), timed_out=False)


@pytest.fixture
def recorded_refund_run(tmp_path, monkeypatch):
    monkeypatch.setenv("TACTUS_MOCK_MODE", "1")
    monkeypatch.chdir(tmp_path)
    procedure_file = tmp_path / "refunds.tac"
    procedure_file.write_text(REFUND_PROCEDURE)
    operator_policy_file = tmp_path / "limits.dw"
    operator_policy_file.write_text(OPERATOR_POLICY)
    runtime = TactusRuntime(
        procedure_id=default_procedure_id_for_file(procedure_file),
        storage_backend=FileStorage(str(tmp_path / ".tac" / "storage")),
        hitl_handler=ApprovingHuman(),
        source_file_path=str(procedure_file),
        operator_policy_file=operator_policy_file,
    )
    runtime.mock_manager = MockManager()
    set_current_mock_manager(runtime.mock_manager)
    runtime.mock_all_agents = True
    runtime.external_agent_mocks = {
        "support": [
            {
                "message": "Done.",
                "tool_calls": [
                    {"tool": "refund", "args": {"order_id": "A100", "amount": 5000}},
                    {"tool": "refund", "args": {"order_id": "A100", "amount": 50}},
                    {"tool": "refund", "args": {"order_id": "A100", "amount": 50}},
                    {"tool": "done", "args": {"reason": "Refunded"}},
                ],
            }
        ]
    }
    import asyncio

    execution_result = asyncio.run(runtime.execute(REFUND_PROCEDURE, format="lua"))
    assert execution_result["success"] is True, execution_result
    return procedure_file, operator_policy_file


def run_cli(*arguments):
    return CliRunner().invoke(app, list(map(str, arguments)), catch_exceptions=False)


def test_validate_reports_each_layer_and_its_rule_count(recorded_refund_run):
    procedure_file, operator_policy_file = recorded_refund_run
    command_result = run_cli("policy", "validate", procedure_file, "--policy", operator_policy_file)
    assert command_result.exit_code == 0, command_result.output
    assert f"author policy ({procedure_file}): OK, 2 rules" in command_result.output
    assert "operator policy" in command_result.output and "OK, 3 rules" in command_result.output
    assert "Set aside for this run: no_wire_transfers" in command_result.output


def test_validate_fails_with_the_runs_diagnostic(tmp_path):
    procedure_file = tmp_path / "typo.tac"
    procedure_file.write_text(
        REFUND_PROCEDURE.replace('Action::"refund"::response', 'Action::"refnd"::response')
    )
    command_result = run_cli("policy", "validate", procedure_file)
    assert command_result.exit_code == 1
    assert "Policy error in" in command_result.output
    assert "refnd" in command_result.output


def test_schema_lists_the_procedures_actions(recorded_refund_run):
    procedure_file, _ = recorded_refund_run
    command_result = run_cli("policy", "schema", procedure_file)
    assert command_result.exit_code == 0, command_result.output
    assert 'action "refund"' in command_result.output
    assert 'action "model.call"' in command_result.output


def test_explain_uses_dogwoods_explainer(recorded_refund_run):
    procedure_file, operator_policy_file = recorded_refund_run
    command_result = run_cli("policy", "explain", procedure_file, "--policy", operator_policy_file)
    assert command_result.exit_code == 0, command_result.output
    assert "FORBID any principal to perform refund on any resource" in command_result.output
    assert "operator policy" in command_result.output


def test_replay_with_the_same_policy_changes_nothing(recorded_refund_run):
    procedure_file, operator_policy_file = recorded_refund_run
    command_result = run_cli("policy", "replay", procedure_file, "--policy", operator_policy_file)
    assert command_result.exit_code == 0, command_result.output
    assert (
        f"from run {default_procedure_id_for_file(procedure_file)} "
        "against the current policy"
    ) in command_result.output
    assert "No decision would change." in command_result.output


def test_replay_reports_decisions_a_changed_policy_would_make_differently(recorded_refund_run):
    procedure_file, operator_policy_file = recorded_refund_run
    operator_policy_file.write_text(OPERATOR_POLICY.replace('decimal("100.0")', 'decimal("10.0")'))
    command_result = run_cli("policy", "replay", procedure_file, "--policy", operator_policy_file)
    assert command_result.exit_code == 0, command_result.output
    assert "2 decisions would change:" in command_result.output
    assert "refund (agent support)" in command_result.output
    assert "was allow, now deny (operator: refund_cap)" in command_result.output


def test_replay_without_a_recorded_run_says_how_to_record_one(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    procedure_file = tmp_path / "refunds.tac"
    procedure_file.write_text(REFUND_PROCEDURE)
    command_result = run_cli("policy", "replay", procedure_file)
    assert command_result.exit_code == 1
    assert "tactus run --storage file" in command_result.output


def test_export_writes_a_bundle_dogwood_replays_to_the_recorded_verdicts(
    recorded_refund_run, tmp_path
):
    procedure_file, operator_policy_file = recorded_refund_run
    bundle_directory = tmp_path / "exported-run"
    command_result = run_cli(
        "policy",
        "export",
        procedure_file,
        "--policy",
        operator_policy_file,
        "--to",
        bundle_directory,
    )
    assert command_result.exit_code == 0, command_result.output
    assert "different verdicts" not in command_result.output
    schema_text = (bundle_directory / "schema.cedarschema").read_text()
    trace_text = (bundle_directory / "trace.log").read_text()
    for layer in ("author", "operator"):
        expected_verdicts = (bundle_directory / f"expected-{layer}.txt").read_text().split()
        replayed_verdicts = [
            verdict["verdict"]
            for verdict in dogwood.replay(
                (bundle_directory / f"{layer}.dw").read_text(), schema_text, trace_text
            )["verdicts"]
        ]
        assert replayed_verdicts == expected_verdicts
    assert (bundle_directory / "expected-author.txt").read_text().split() == [
        "allow",
        "allow",
        "allow",
        "deny",
        "allow",
    ]
    assert (bundle_directory / "expected-operator.txt").read_text().split() == [
        "allow",
        "deny",
        "allow",
        "allow",
        "allow",
    ]
    assert json.dumps("A100") in trace_text
