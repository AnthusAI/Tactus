import importlib
import sys
import typing

import pytest

from tactus.primitives.tool import ToolPrimitive
import tactus.primitives.tool_handle as tool_handle

ToolHandle = tool_handle.ToolHandle


def test_tool_handle_sync_call_records():
    primitive = ToolPrimitive()

    def impl(args):
        return args["x"] + 1

    handle = ToolHandle("inc", impl, tool_primitive=primitive)
    result = handle({"x": 1})
    assert result == 2
    assert primitive.called("inc") is True
    assert handle.last_result() == 2


def test_tool_handle_async_call():
    async def impl(args):
        return args["x"] * 2

    handle = ToolHandle("double", impl, is_async=True)
    result = handle({"x": 2})
    assert result == 4


def test_tool_handle_helpers_without_primitive():
    handle = ToolHandle("noop", lambda args: "ok")
    assert handle.called() is False
    assert handle.last_call() is None
    assert handle.last_result() is None
    assert handle.call_count() == 0
    handle.reset()


def test_tool_handle_normalizes_none_arguments():
    handle = ToolHandle("noop", lambda args: args)
    assert handle.call(None) == {}


def test_tool_handle_call_count_and_reset():
    primitive = ToolPrimitive()
    handle = ToolHandle("count", lambda args: args["x"], tool_primitive=primitive)
    handle({"x": 1})
    handle({"x": 2})
    assert handle.call_count() == 2
    handle.reset()
    assert handle.call_count() == 0


def test_lua_table_to_dict_nested():
    handle = ToolHandle("noop", lambda args: args)
    data = {"a": {"b": 1}}
    assert handle._lua_table_to_dict(data) == data


def test_lua_table_to_dict_none_and_scalar():
    handle = ToolHandle("noop", lambda args: args)
    assert handle._lua_table_to_dict(None) == {}
    assert handle._lua_table_to_dict("x") == "x"


def test_tool_receives_lists_for_arrays_that_crossed_into_lua(tmp_path):
    """Regression: since 0.56.0 the Lua object boundary turns Python lists into Lua
    tables. Passing such a value on to a tool must give the tool lists again, not
    dicts keyed 1..n."""
    from tactus.core.lua_sandbox import LuaSandbox

    received = {}

    def record(review):
        received["review"] = review
        return "ok"

    sandbox = LuaSandbox(base_path=str(tmp_path))
    sandbox.inject_primitive("record", ToolHandle("record", record))
    sandbox.set_global(
        "result",
        {
            "output": {
                "findings": [
                    {"title": "first", "lines": [1, 2]},
                    {"title": "second", "lines": []},
                ],
                "revisionNotes": [],
                "summary": {"score": 3},
            }
        },
    )

    assert sandbox.execute("return record({review = result.output})") == "ok"
    assert received["review"] == {
        "findings": [
            {"title": "first", "lines": [1, 2]},
            {"title": "second", "lines": []},
        ],
        "revisionNotes": [],
        "summary": {"score": 3},
    }


def test_lua_table_conversion_keeps_sparse_and_mixed_tables_as_dicts(tmp_path):
    from tactus.core.lua_sandbox import LuaSandbox

    sandbox = LuaSandbox(base_path=str(tmp_path))
    handle = ToolHandle("noop", lambda args: args)
    table = sandbox.lua.eval("{ sparse = {[1] = 'a', [3] = 'c'}, mixed = {'a', key = 'b'} }")
    assert handle._lua_table_to_dict(table) == {
        "sparse": {1: "a", 3: "c"},
        "mixed": {1: "a", "key": "b"},
    }


def test_lua_table_conversion_keeps_the_outer_arguments_table_a_dict(tmp_path):
    from tactus.core.lua_sandbox import LuaSandbox

    sandbox = LuaSandbox(base_path=str(tmp_path))
    handle = ToolHandle("noop", lambda args: args)
    assert handle._lua_table_to_dict(sandbox.lua.eval("{}")) == {}


def test_lua_table_conversion_keeps_python_dicts_as_dicts():
    handle = ToolHandle("noop", lambda args: args)
    assert handle._lua_table_to_dict({"a": {}, "b": {"c": [1]}}) == {"a": {}, "b": {"c": [1]}}


@pytest.mark.asyncio
async def test_run_async_with_running_loop_and_nest_asyncio(monkeypatch):
    async def impl(_args):
        return "ok"

    handle = ToolHandle("async", impl, is_async=True)

    class DummyNest:
        @staticmethod
        def apply(loop):
            return loop

    monkeypatch.setitem(sys.modules, "nest_asyncio", DummyNest)

    result = handle.call({"x": 1})
    # Running-loop path executes in a helper thread and returns coroutine output.
    assert result == "ok"


@pytest.mark.asyncio
async def test_run_async_with_running_loop_without_nest_asyncio(monkeypatch):
    async def impl(_args):
        return "ok"

    handle = ToolHandle("async", impl, is_async=True)

    orig_import = __import__

    def fake_import(name, *args, **kwargs):
        if name == "nest_asyncio":
            raise ImportError("no")
        return orig_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", fake_import)

    result = handle.call({"x": 1})
    assert result == "ok"


@pytest.mark.asyncio
async def test_run_async_with_running_loop_thread_exception(monkeypatch):
    async def impl(_args):
        raise ValueError("boom")

    handle = ToolHandle("async", impl, is_async=True)

    orig_import = __import__

    def fake_import(name, *args, **kwargs):
        if name == "nest_asyncio":
            raise ImportError("no")
        return orig_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", fake_import)

    with pytest.raises(ValueError, match="boom"):
        handle.call({"x": 1})


def test_tool_handle_repr():
    handle = ToolHandle("noop", lambda args: args)
    assert repr(handle) == "ToolHandle('noop')"


def test_type_checking_import_path():
    original = typing.TYPE_CHECKING
    try:
        typing.TYPE_CHECKING = True
        importlib.reload(tool_handle)
    finally:
        typing.TYPE_CHECKING = original
        importlib.reload(tool_handle)
