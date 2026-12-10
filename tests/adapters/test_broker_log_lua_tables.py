import lupa

from tactus.adapters.broker_log import json_safe_event_payload
from tactus.protocols.models import LogEvent


def test_a_log_event_holding_a_lua_table_reaches_the_broker_as_plain_data():
    lua = lupa.LuaRuntime()
    seen = lua.eval('{["m-1"] = true, nested = {1, 2}}')
    event = LogEvent(level="INFO", message="state", context={"value": seen})
    payload = json_safe_event_payload(event)
    assert payload["context"]["value"] == {"m-1": True, "nested": [1, 2]}


def test_a_sandbox_result_holding_a_lua_table_serializes():
    import json

    from tactus.sandbox.protocol import ExecutionResult, ExecutionStatus

    lua = lupa.LuaRuntime()
    result = ExecutionResult(
        status=ExecutionStatus.SUCCESS,
        result={"state": {"seen": lua.eval('{["m-1"] = true}')}},
    )
    assert json.loads(result.to_json())["result"]["state"]["seen"] == {"m-1": True}
