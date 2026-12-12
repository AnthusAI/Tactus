import pytest

from tactus.ide.server import create_app
from tactus.policy.vocabulary import NumberPolicyFieldType, ToolInputDoesNotMatchDeclaration


def test_number_with_more_than_four_decimal_places_is_refused_not_rounded():
    with pytest.raises(ToolInputDoesNotMatchDeclaration):
        NumberPolicyFieldType().policy_value_for(100.00004)


def test_number_with_four_decimal_places_is_accepted():
    assert str(NumberPolicyFieldType().policy_value_for(100.0001)) == "100.0001"


def test_ide_backend_refuses_foreign_origin_and_foreign_host():
    client = create_app().test_client()
    assert client.get("/health", headers={"Origin": "http://evil.example"}).status_code == 403
    assert client.get("/health", headers={"Host": "rebind.example"}).status_code == 403
    assert client.get("/health", headers={"Origin": "http://localhost:3000"}).status_code == 200
    assert client.get("/health").status_code == 200


def test_stdlib_loader_module_cannot_be_required_but_io_json_can(tmp_path):
    from tactus.core.lua_sandbox import LuaSandbox

    sandbox = LuaSandbox(base_path=str(tmp_path))
    assert sandbox.execute('return require("tactus.io.json") ~= nil') is True
    with pytest.raises(Exception):
        sandbox.execute('return require("tactus.loader")')


def test_assignment_interception_callback_is_not_a_visible_global(tmp_path):
    from tactus.core.lua_sandbox import LuaSandbox

    sandbox = LuaSandbox(base_path=str(tmp_path))
    seen = []
    sandbox.setup_assignment_interception(lambda name, value: seen.append(name))
    assert sandbox.execute("return _tactus_intercept_callback") is None
    sandbox.execute("brand_new_global = 1")
    assert "brand_new_global" in seen


async def test_broker_rejects_missing_token_and_accepts_right_one(monkeypatch):
    from tactus.broker.client import BrokerClient
    from tactus.broker.server import TcpBrokerServer

    server = TcpBrokerServer(host="127.0.0.1", port=0, access_token="secret-token")
    await server.start()
    try:
        endpoint = f"tcp://127.0.0.1:{server.bound_port}"
        monkeypatch.delenv("TACTUS_BROKER_TOKEN", raising=False)
        with pytest.raises(Exception):
            await BrokerClient(endpoint).call_tool(name="host.ping", args={})
        monkeypatch.setenv("TACTUS_BROKER_TOKEN", "secret-token")
        assert await BrokerClient(endpoint).call_tool(name="host.ping", args={}) is not None
    finally:
        await server.aclose()
