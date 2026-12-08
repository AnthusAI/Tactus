import asyncio
import textwrap

import pytest

from tactus.adapters.memory import MemoryStorage
from tactus.broker.client import BrokerClient
from tactus.broker.server import BrokerServer
from tactus.core.mocking import MockManager, set_current_mock_manager
from tactus.core.runtime import TactusRuntime
from tactus.policy.host_policy_service import HostPolicyService
from tactus.policy.remote_decision_point import (
    RemotePolicyDecisionPoint,
    policy_message_sender_through_broker,
)
from tactus.testing.mock_hitl import MockHITLHandler

REFUND_PROCEDURE = textwrap.dedent("""
    local done = require("tactus.tools.done")

    support = Agent {
        provider = "openai",
        model = "gpt-4o-mini",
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
    """)

REFUND_TURNS = [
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


@pytest.fixture(autouse=True)
def mock_mode(monkeypatch):
    monkeypatch.setenv("TACTUS_MOCK_MODE", "1")


def runtime_inside_the_container(tmp_path, host_policy_message_sender):
    procedure_file = tmp_path / "refunds.tac"
    procedure_file.write_text(REFUND_PROCEDURE)
    runtime = TactusRuntime(
        procedure_id="sandboxed-refunds",
        storage_backend=MemoryStorage(),
        hitl_handler=MockHITLHandler(),
        source_file_path=str(procedure_file),
    )
    runtime.host_policy_message_sender = host_policy_message_sender
    runtime.mock_manager = MockManager()
    set_current_mock_manager(runtime.mock_manager)
    runtime.mock_all_agents = True
    runtime.external_agent_mocks = {"support": REFUND_TURNS}
    return runtime


def refund_explanations(runtime):
    return [
        (decision.verdict, decision.explanation if not decision.allowed else "")
        for decision in runtime.policy_decision_point.decision_history
        if decision.action_name == "refund"
    ]


@pytest.mark.asyncio
async def test_the_host_decides_with_the_operator_policy_the_container_never_sees(tmp_path):
    host_policy_service = HostPolicyService(
        operator_policy_source=OPERATOR_POLICY, operator_policy_source_label="limits.dw"
    )
    runtime = runtime_inside_the_container(tmp_path, host_policy_service.handle_policy_message)
    execution_result = await runtime.execute(REFUND_PROCEDURE, format="lua")
    assert execution_result["success"] is True, execution_result
    assert isinstance(runtime.policy_decision_point, RemotePolicyDecisionPoint)
    assert runtime.operator_policy_source is None
    assert runtime.policy_decision_point.layers == ["operator", "author"]
    assert [verdict for verdict, _ in refund_explanations(runtime)] == ["deny", "allow", "deny"]
    first_denial = runtime.policy_decision_point.decision_history[1]
    assert first_denial.denial_message() == "Denied by policy (operator: refund_cap)"


@pytest.mark.asyncio
async def test_an_unreachable_host_denies_every_action(tmp_path):
    answers_until_installed = []
    host_policy_service = HostPolicyService()

    def host_that_goes_away_after_installing(policy_message):
        if answers_until_installed:
            raise ConnectionError("broker closed")
        answers_until_installed.append(True)
        return host_policy_service.handle_policy_message(policy_message)

    runtime = runtime_inside_the_container(tmp_path, host_that_goes_away_after_installing)
    execution_result = await runtime.execute(REFUND_PROCEDURE, format="lua")
    assert execution_result["success"] is False
    first_decision = runtime.policy_decision_point.decision_history[0]
    assert first_decision.action_name == "model.call"
    assert first_decision.denial_message() == (
        "Denied by policy (host: the host's policy could not be reached)"
    )


@pytest.mark.asyncio
async def test_a_host_that_cannot_be_reached_at_start_stops_the_run(tmp_path):
    def unreachable_host(policy_message):
        raise ConnectionError("no broker")

    runtime = runtime_inside_the_container(tmp_path, unreachable_host)
    execution_result = await runtime.execute(REFUND_PROCEDURE, format="lua")
    assert execution_result["success"] is False
    assert "the host's policy could not be reached" in execution_result["error"]


def broker_serving_in_its_own_thread(socket_path, policy_handler):
    import threading

    broker_loop = asyncio.new_event_loop()
    broker_ready = threading.Event()
    broker_holder = {}

    def serve_broker():
        asyncio.set_event_loop(broker_loop)

        async def start_broker():
            broker_server = BrokerServer(socket_path, policy_handler=policy_handler)
            await broker_server.start()
            broker_holder["server"] = broker_server
            broker_ready.set()

        broker_loop.run_until_complete(start_broker())
        broker_loop.run_forever()

    broker_thread = threading.Thread(target=serve_broker, daemon=True)
    broker_thread.start()
    broker_ready.wait(timeout=10)

    def stop_broker():
        asyncio.run_coroutine_threadsafe(broker_holder["server"].aclose(), broker_loop).result(10)
        broker_loop.call_soon_threadsafe(broker_loop.stop)
        broker_thread.join(timeout=10)

    return stop_broker


@pytest.mark.asyncio
async def test_policy_requests_travel_through_the_broker(tmp_path):
    host_policy_service = HostPolicyService(operator_policy_source=OPERATOR_POLICY)
    socket_path = tmp_path / "broker.sock"
    stop_broker = broker_serving_in_its_own_thread(
        socket_path, host_policy_service.handle_policy_message
    )
    try:
        runtime = runtime_inside_the_container(
            tmp_path, policy_message_sender_through_broker(BrokerClient(socket_path))
        )
        execution_result = await runtime.execute(REFUND_PROCEDURE, format="lua")
    finally:
        stop_broker()
    assert execution_result["success"] is True, execution_result
    assert [verdict for verdict, _ in refund_explanations(runtime)] == ["deny", "allow", "deny"]
