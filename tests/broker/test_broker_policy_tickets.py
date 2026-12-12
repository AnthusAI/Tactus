import asyncio

import pytest

from tactus.broker.client import BrokerClient
from tactus.broker.protocol import PRE_AUTH_MAX_MESSAGE_SIZE, write_message
from tactus.broker.server import TcpBrokerServer
from tactus.broker.tickets import BrokerTicketLedger, arguments_hash_for
from tactus.policy.host_policy_service import HostPolicyService

TOKEN = "per-run-token"


class RecordingPolicyService(HostPolicyService):
    def __init__(self):
        super().__init__()
        self.messages = []

    def handle_policy_message(self, policy_message):
        self.messages.append(dict(policy_message))
        return super().handle_policy_message(policy_message)


@pytest.fixture
async def broker_with_policy(monkeypatch):
    service = RecordingPolicyService()
    server = TcpBrokerServer(
        host="127.0.0.1",
        port=0,
        access_token=TOKEN,
        policy_handler=service.handle_policy_message,
    )
    await server.start()
    monkeypatch.setenv("TACTUS_BROKER_TOKEN", TOKEN)
    endpoint = f"tcp://127.0.0.1:{server.bound_port}"
    yield server, service, endpoint
    await server.aclose()


async def ticket_for(client, method, params):
    answer = await client.policy_request(
        {
            "operation": "request",
            "ticket_for": {"method": method, "arguments_hash": arguments_hash_for(method, params)},
        }
    )
    assert answer["ok"] is True
    return answer["ticket"]


async def raw_request(client, method, params):
    events = []
    async for event in client._request(method, params):
        events.append(event)
    return events[-1]


async def test_a_call_without_a_ticket_is_refused(broker_with_policy):
    _, _, endpoint = broker_with_policy
    answer = await raw_request(
        BrokerClient(endpoint), "tool.call", {"name": "host.ping", "args": {}}
    )
    assert answer["event"] == "error"
    assert answer["error"]["type"] == "PolicyTicketRequired"


async def test_a_ticket_lets_exactly_one_call_through(broker_with_policy):
    _, _, endpoint = broker_with_policy
    client = BrokerClient(endpoint)
    params = {"name": "host.ping", "args": {}}
    ticket = await ticket_for(client, "tool.call", params)
    first = await raw_request(client, "tool.call", {**params, "ticket": ticket})
    assert first["event"] == "done"
    replay = await raw_request(client, "tool.call", {**params, "ticket": ticket})
    assert replay["error"]["type"] == "PolicyTicketRequired"


async def test_a_ticket_for_other_arguments_or_another_method_is_refused(broker_with_policy):
    _, _, endpoint = broker_with_policy
    client = BrokerClient(endpoint)
    ticket = await ticket_for(client, "tool.call", {"name": "host.ping", "args": {"a": 1}})
    other_arguments = await raw_request(
        client, "tool.call", {"name": "host.ping", "args": {"a": 2}, "ticket": ticket}
    )
    assert other_arguments["error"]["type"] == "PolicyTicketRequired"
    ticket = await ticket_for(client, "tool.call", {"name": "host.ping", "args": {}})
    other_method = await raw_request(client, "mcp.list_tools", {"server": "x", "ticket": ticket})
    assert other_method["error"]["type"] == "PolicyTicketRequired"


async def test_a_forged_ticket_is_refused(broker_with_policy):
    _, _, endpoint = broker_with_policy
    answer = await raw_request(
        BrokerClient(endpoint), "tool.call", {"name": "host.ping", "args": {}, "ticket": "forged"}
    )
    assert answer["error"]["type"] == "PolicyTicketRequired"


def test_an_expired_ticket_is_refused():
    now = [0.0]
    ledger = BrokerTicketLedger(lifetime_seconds=60.0, clock=lambda: now[0])
    ticket = ledger.issue("tool.call", "hash")
    now[0] = 61.0
    assert ledger.consume(ticket.identifier, "tool.call", "hash") is None


async def test_the_client_requests_a_ticket_and_the_call_succeeds(broker_with_policy, monkeypatch):
    _, service, endpoint = broker_with_policy
    monkeypatch.setenv("TACTUS_BROKER_REQUIRES_TICKETS", "1")
    result = await BrokerClient(endpoint).call_tool(name="host.ping", args={})
    assert result is not None
    assert service.messages and "ticket_for" in service.messages[0]


async def test_a_broker_without_policy_handler_needs_no_ticket(monkeypatch):
    server = TcpBrokerServer(host="127.0.0.1", port=0, access_token=TOKEN)
    await server.start()
    try:
        monkeypatch.setenv("TACTUS_BROKER_TOKEN", TOKEN)
        monkeypatch.setenv("TACTUS_BROKER_REQUIRES_TICKETS", "1")
        client = BrokerClient(f"tcp://127.0.0.1:{server.bound_port}")
        assert await client.call_tool(name="host.ping", args={}) is not None
    finally:
        await server.aclose()


async def test_an_oversized_frame_before_authentication_is_refused():
    server = TcpBrokerServer(host="127.0.0.1", port=0, access_token=TOKEN)
    await server.start()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", server.bound_port)
        writer.write(f"{PRE_AUTH_MAX_MESSAGE_SIZE + 1:010d}\n".encode())
        await writer.drain()
        data = await asyncio.wait_for(reader.read(), timeout=5)
        assert b"exceeds limit" in data
        writer.close()
    finally:
        await server.aclose()


async def test_a_large_authenticated_request_still_works(monkeypatch):
    server = TcpBrokerServer(host="127.0.0.1", port=0, access_token=TOKEN)
    await server.start()
    try:
        monkeypatch.setenv("TACTUS_BROKER_TOKEN", TOKEN)
        client = BrokerClient(f"tcp://127.0.0.1:{server.bound_port}")
        result = await client.call_tool(
            name="host.echo", args={"padding": "x" * (PRE_AUTH_MAX_MESSAGE_SIZE * 2)}
        )
        assert result is not None
    finally:
        await server.aclose()


async def test_an_oversized_frame_without_the_auth_frame_first_is_not_read_in_full(monkeypatch):
    server = TcpBrokerServer(host="127.0.0.1", port=0, access_token=TOKEN)
    await server.start()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", server.bound_port)
        await write_message(
            writer,
            {
                "id": "1",
                "method": "tool.call",
                "params": {"name": "host.ping", "pad": "x" * 100000},
            },
        )
        data = await asyncio.wait_for(reader.read(), timeout=5)
        assert b"exceeds limit" in data
        writer.close()
    finally:
        await server.aclose()


async def test_the_server_closes_a_silent_unauthenticated_connection(monkeypatch):
    monkeypatch.setattr("tactus.broker.server.PRE_AUTH_READ_TIMEOUT_SECONDS", 0.2)
    server = TcpBrokerServer(host="127.0.0.1", port=0, access_token=TOKEN)
    await server.start()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", server.bound_port)
        data = await asyncio.wait_for(reader.read(), timeout=5)
        assert b"Timeout" in data or data == b"" or b"error" in data
        writer.close()
    finally:
        await server.aclose()


async def test_the_broker_decides_and_records_a_ticketed_host_call_itself(monkeypatch):
    service = HostPolicyService(operator_policy_source="permit (principal, action, resource);")
    installed = service.handle_policy_message(
        {
            "operation": "install",
            "tool_declarations": [],
            "procedure_name": "p",
            "run_identifier": "r",
        }
    )
    assert installed["session"]
    server = TcpBrokerServer(
        host="127.0.0.1", port=0, access_token=TOKEN, policy_handler=service.handle_policy_message
    )
    await server.start()
    try:
        monkeypatch.setenv("TACTUS_BROKER_TOKEN", TOKEN)
        monkeypatch.setenv("TACTUS_BROKER_REQUIRES_TICKETS", "1")
        client = BrokerClient(f"tcp://127.0.0.1:{server.bound_port}")
        assert await client.call_tool(name="host.ping", args={}) is not None
        layered_decision_point = service._layered_decision_points_by_session[installed["session"]]
        recorded = [
            recorded_event.event.kind
            for layer_decision_point in layered_decision_point.layer_decision_points
            for recorded_event in layer_decision_point[1].recorded_events
        ]
        assert recorded.count("response") == 1
        container_outcome = service.handle_policy_message(
            {
                "operation": "record_outcome",
                "session": installed["session"],
                "event": {
                    "kind": "response",
                    "action_name": "host.call",
                    "action_group": "Host",
                    "agent_name": "",
                    "input_arguments": {"name": "host.ping"},
                },
            }
        )
        assert container_outcome == {"ok": True}
        recorded_after = [
            recorded_event.event.kind
            for layer_decision_point in layered_decision_point.layer_decision_points
            for recorded_event in layer_decision_point[1].recorded_events
        ]
        assert recorded_after.count("response") == 1
    finally:
        await server.aclose()


async def test_emitted_events_and_control_requests_are_validated(broker_with_policy):
    _, _, endpoint = broker_with_policy
    client = BrokerClient(endpoint)
    assert (await raw_request(client, "events.emit", {"event": "nope"}))["event"] == "error"
    assert (await raw_request(client, "events.emit", {"event": {"event_type": 5}}))[
        "event"
    ] == "error"
    assert (await raw_request(client, "control.request", {"request": {"message": 5}}))[
        "event"
    ] == "error"


def test_control_request_prompts_are_tagged_as_from_the_sandboxed_procedure():
    from tactus.broker.payload_checks import sandboxed_control_request

    labelled, problem = sandboxed_control_request({"message": "Delete everything?", "metadata": {}})
    assert problem is None
    assert labelled["message"].startswith("[Sandboxed procedure] ")
    assert labelled["metadata"]["origin"] == "sandboxed_procedure"
