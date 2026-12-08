"""
Conformance suite for the Lua sandbox.

Each test states one promise that docs/SANDBOXING.md makes about procedure
code, and checks it against a real LuaSandbox or TactusRuntime. A failure here
means procedure code can reach something the runtime did not deliberately
hand it.
"""

import dataclasses
import os
import time

import lupa
import pytest
from pydantic import BaseModel

from tactus.adapters.memory import MemoryStorage
from tactus.core.lua_object_boundary import (
    RUNTIME_OBJECT_READABLE_ATTRIBUTE_NAMES,
    LuaBoundaryCallable,
    readable_attribute_names_for_class,
)
from tactus.core.lua_sandbox import (
    LuaSandbox,
    LuaSandboxError,
    LuaSandboxMemoryLimitExceeded,
    LuaSandboxTimeBudgetExceeded,
)
from tactus.core.runtime import TactusRuntime
from tactus.primitives.log import LogPrimitive
from tactus.primitives.procedure import ProcedurePrimitive


@pytest.fixture
def sandbox(tmp_path):
    return LuaSandbox(base_path=str(tmp_path))


def lua_value_is_unavailable(sandbox, lua_expression):
    try:
        value = sandbox.execute(f"return {lua_expression}")
    except LuaSandboxError:
        return True
    return value is None or value is False


HOST_FACILITIES_THE_DOCUMENTATION_EXCLUDES = [
    "python",
    "package.loaded.python",
    "io",
    "package.loaded.io",
    "package.loaded.os",
    "package.loaded.debug",
    "package.loadlib",
    "package.searchpath",
    "load",
    "loadfile",
    "dofile",
    "string.dump",
    "os.execute",
    "os.getenv",
    "os.remove",
    "debug.sethook",
    "debug.getlocal",
    "debug.getupvalue",
    "debug.getregistry",
    "debug.getmetatable",
    "debug.setmetatable",
]


@pytest.mark.parametrize("lua_expression", HOST_FACILITIES_THE_DOCUMENTATION_EXCLUDES)
def test_documented_exclusions_hold(sandbox, lua_expression):
    assert lua_value_is_unavailable(sandbox, lua_expression)


def test_host_python_cannot_be_evaluated_from_lua(sandbox):
    with pytest.raises(LuaSandboxError):
        sandbox.execute("return python.eval('1 + 1')")


def test_c_modules_cannot_be_loaded(sandbox):
    assert sandbox.execute("return package.cpath") == ""
    assert sandbox.execute("return #package.searchers") == 4


def test_host_helper_functions_are_not_globals(sandbox):
    global_names = set(
        sandbox.execute("local n = {} for k in pairs(_G) do n[#n+1] = k end return n").values()
    )
    leaked_helper_names = {name for name in global_names if name.startswith("_") and name != "_G"}
    assert leaked_helper_names == set() or leaked_helper_names == {"_VERSION"}


def test_shared_metatables_are_locked(sandbox):
    sandbox.inject_primitive("Log", LogPrimitive(procedure_id="conformance"))
    assert sandbox.execute('return getmetatable("")') is False
    assert sandbox.execute("return getmetatable(Log)") is False


def test_precompiled_bytecode_modules_are_refused(sandbox, tmp_path):
    unsandboxed_runtime = lupa.LuaRuntime(encoding=None)
    bytecode = unsandboxed_runtime.eval("string.dump(function() return 42 end)")
    (tmp_path / "precompiled.tac").write_bytes(bytecode)

    with pytest.raises(LuaSandboxError):
        sandbox.execute('return require("precompiled")')


def test_project_modules_still_load_from_source(sandbox, tmp_path):
    (tmp_path / "helpers.tac").write_text("return { answer = function() return 42 end }")

    assert sandbox.execute('return require("helpers").answer()') == 42


def test_modules_cannot_escape_the_project_through_a_link(sandbox, tmp_path):
    outside_directory = tmp_path.parent / f"{tmp_path.name}-outside"
    outside_directory.mkdir()
    (outside_directory / "outside.tac").write_text("return 'escaped'")
    os.symlink(outside_directory / "outside.tac", tmp_path / "linked.tac")

    with pytest.raises(LuaSandboxError):
        sandbox.execute('return require("linked")')


def test_runtime_internals_on_a_primitive_are_not_readable(sandbox):
    procedure_primitive = ProcedurePrimitive(
        execution_context=object(), runtime_factory=lambda *arguments: None, lua_sandbox=sandbox
    )
    sandbox.inject_primitive("Procedure", procedure_primitive)

    for internal_attribute_name in ("execution_context", "lua_sandbox", "runtime_factory"):
        with pytest.raises(LuaSandboxError):
            sandbox.execute(f"return Procedure.{internal_attribute_name}")


def test_only_listed_attributes_of_runtime_objects_are_readable(sandbox):
    sandbox.inject_primitive("Log", LogPrimitive(procedure_id="conformance"))

    assert sandbox.execute("return type(Log.info)") == "userdata"
    for unlisted_attribute_name in ("procedure_id", "logger", "log_handler", "__class__"):
        with pytest.raises(LuaSandboxError):
            sandbox.execute(f"return Log.{unlisted_attribute_name}")


def test_runtime_objects_cannot_be_modified_from_a_procedure(sandbox):
    sandbox.inject_primitive("Log", LogPrimitive(procedure_id="conformance"))

    with pytest.raises(LuaSandboxError):
        sandbox.execute("Log.info = function() end")
    with pytest.raises(LuaSandboxError):
        sandbox.execute("Log.procedure_id = 'changed'")


class HostObjectWithoutAllowList:
    def __init__(self):
        self.secret = "hidden"

    def method(self):
        return "hidden"


def test_objects_without_an_allow_list_are_opaque_but_can_be_passed_back(sandbox):
    received_values = []
    host_object = HostObjectWithoutAllowList()
    sandbox.set_global("host_object", host_object)
    sandbox.set_global("give_back", lambda value: received_values.append(value))

    for attribute_name in ("secret", "method", "__dict__", "__class__"):
        with pytest.raises(LuaSandboxError):
            sandbox.execute(f"return host_object.{attribute_name}")
    sandbox.execute("give_back(host_object)")

    assert received_values == [host_object]


class HostObjectWithAllowList:
    lua_readable_attribute_names = frozenset({"visible"})

    def __init__(self):
        self.visible = "shown"
        self.hidden = "hidden"


def test_host_classes_can_declare_their_own_allow_list(sandbox):
    sandbox.set_global("host_object", HostObjectWithAllowList())

    assert sandbox.execute("return host_object.visible") == "shown"
    with pytest.raises(LuaSandboxError):
        sandbox.execute("return host_object.hidden")


def test_values_returned_to_a_procedure_are_plain_lua_tables(sandbox):
    sandbox.set_global(
        "fetch_collection",
        lambda: {"items": [{"name": "first"}, {"name": "second"}], "count": 2},
    )

    assert sandbox.execute("return type(fetch_collection())") == "table"
    assert sandbox.execute("return type(fetch_collection().items)") == "table"
    assert sandbox.execute("return #fetch_collection().items") == 2
    assert sandbox.execute("return fetch_collection().items[1].name") == "first"
    assert (
        sandbox.execute("local n = 0 for _ in pairs(fetch_collection()) do n = n + 1 end return n")
        == 2
    )


@dataclasses.dataclass
class PlainRecord:
    title: str
    tags: list


class PlainModel(BaseModel):
    title: str
    tags: list


def test_records_returned_to_a_procedure_become_tables(sandbox):
    sandbox.set_global("fetch_record", lambda: PlainRecord(title="record", tags=["a"]))
    sandbox.set_global("fetch_model", lambda: PlainModel(title="model", tags=["b"]))

    assert sandbox.execute("return type(fetch_record())") == "table"
    assert sandbox.execute("return fetch_record().tags[1]") == "a"
    assert sandbox.execute("return type(fetch_model())") == "table"
    assert sandbox.execute("return fetch_model().title") == "model"


def test_raw_python_containers_reaching_lua_are_read_only_and_converted(sandbox):
    sandbox.lua.globals()["raw_mapping"] = {"nested": {"value": 1}, "listing": [1, 2]}

    assert sandbox.execute("return type(raw_mapping.nested)") == "table"
    assert sandbox.execute("return raw_mapping.nested.value") == 1
    assert sandbox.execute("return raw_mapping.missing") is None
    assert sandbox.execute("return raw_mapping.listing[1]") == 1
    sandbox.lua.globals()["raw_listing"] = ["first", "second"]
    assert sandbox.execute("return raw_listing[1]") == "first"
    assert sandbox.execute("return raw_listing[0]") is None
    with pytest.raises(LuaSandboxError):
        sandbox.execute("raw_mapping.added = 1")
    with pytest.raises(LuaSandboxError):
        sandbox.execute("return raw_mapping.keys()")


def test_python_functions_expose_no_attributes(sandbox):
    def host_function():
        return 1

    sandbox.set_global("host_function", host_function)

    assert isinstance(sandbox.get_global("host_function"), LuaBoundaryCallable)
    for attribute_name in ("__globals__", "__code__", "__closure__", "wrapped_python_callable"):
        with pytest.raises(LuaSandboxError):
            sandbox.execute(f"return host_function.{attribute_name}")


def test_generators_returned_to_a_procedure_are_opaque(sandbox):
    def produce_generator():
        yield 1

    sandbox.set_global("produce_generator", produce_generator)

    for attribute_name in ("gi_frame", "gi_code", "send"):
        with pytest.raises(LuaSandboxError):
            sandbox.execute(f"return produce_generator().{attribute_name}")


def test_classes_handed_to_lua_expose_no_attributes(sandbox):
    sandbox.lua.globals()["HostClass"] = HostObjectWithoutAllowList

    for attribute_name in ("__subclasses__", "__init__", "__dict__", "mro"):
        with pytest.raises(LuaSandboxError):
            sandbox.execute(f"return HostClass.{attribute_name}")


NAMES_THAT_WOULD_HAND_RUNTIME_INTERNALS_TO_LUA = {
    "execution_context",
    "lua_sandbox",
    "runtime",
    "runtime_factory",
    "storage",
    "storage_backend",
    "registry",
    "thread",
    "log_handler",
    "set_runtime",
    "set_tool_registry",
    "record_call",
}


def test_allow_lists_never_name_runtime_internals():
    for class_path, readable_names in RUNTIME_OBJECT_READABLE_ATTRIBUTE_NAMES.items():
        exposed_internal_names = readable_names & NAMES_THAT_WOULD_HAND_RUNTIME_INTERNALS_TO_LUA
        assert not exposed_internal_names, f"{class_path} exposes {exposed_internal_names}"
        assert not any(name.startswith("_") for name in readable_names), class_path


@pytest.mark.asyncio
async def test_every_runtime_object_handed_to_a_procedure_is_allow_listed():
    runtime = TactusRuntime(procedure_id="conformance-globals", storage_backend=MemoryStorage())
    result = await runtime.execute(
        """
        Procedure {
            function(input)
                return { ok = true }
            end
        }
        """,
        format="lua",
    )
    assert result["success"], result

    unlisted_global_types = {}
    for global_name, global_value in runtime.lua_sandbox.lua.globals().items():
        if global_value is None or lupa.lua_type(global_value) is not None:
            continue
        if isinstance(global_value, (bool, int, float, str, bytes)):
            continue
        if callable(global_value) and not readable_attribute_names_for_class(type(global_value)):
            continue
        if readable_attribute_names_for_class(type(global_value)) is None:
            unlisted_global_types[global_name] = type(global_value).__qualname__

    assert unlisted_global_types == {}


def test_memory_limit_stops_a_runaway_allocation_and_the_host_continues(tmp_path):
    limited_sandbox = LuaSandbox(base_path=str(tmp_path), memory_limit_megabytes=20)

    with pytest.raises(LuaSandboxMemoryLimitExceeded):
        limited_sandbox.execute(
            "local t = {} for i = 1, 1e8 do t[i] = string.rep('x', 64) .. i end"
        )

    assert LuaSandbox(base_path=str(tmp_path)).execute("return 1 + 1") == 2


RUNAWAY_LOOPS = {
    "plain loop": "while true do end",
    "loop inside a protected call": "pcall(function() while true do end end) while true do end",
    "protected call retried forever": "while true do pcall(function() while true do end end) end",
    "error handler that swallows": (
        "while true do xpcall(function() while true do end end, function() return 'ok' end) end"
    ),
    "loop inside a coroutine": (
        "local co = coroutine.create(function() while true do end end) "
        "while true do coroutine.resume(co) end"
    ),
    "loop inside a wrapped coroutine": (
        "while true do pcall(coroutine.wrap(function() while true do end end)) end"
    ),
}


@pytest.mark.parametrize("runaway_loop_name", sorted(RUNAWAY_LOOPS))
def test_time_budget_stops_runaway_loops_that_try_to_swallow_it(tmp_path, runaway_loop_name):
    budgeted_sandbox = LuaSandbox(base_path=str(tmp_path), time_budget_seconds=0.3)
    started_at = time.monotonic()

    with pytest.raises(LuaSandboxTimeBudgetExceeded):
        budgeted_sandbox.execute(RUNAWAY_LOOPS[runaway_loop_name])

    assert time.monotonic() - started_at < 5


def test_time_waiting_on_the_host_is_not_charged_to_the_budget(tmp_path):
    budgeted_sandbox = LuaSandbox(base_path=str(tmp_path), time_budget_seconds=0.3)
    budgeted_sandbox.set_global("wait_on_host", lambda: time.sleep(0.4))

    assert budgeted_sandbox.execute("for i = 1, 3 do wait_on_host() end return 'done'") == "done"


@pytest.mark.asyncio
async def test_runtime_applies_the_configured_time_budget():
    runtime = TactusRuntime(
        procedure_id="conformance-time-budget",
        storage_backend=MemoryStorage(),
        external_config={"lua_sandbox": {"time_budget_seconds": 0.3}},
    )
    result = await runtime.execute(
        """
        Procedure {
            function(input)
                while true do end
            end
        }
        """,
        format="lua",
    )

    assert result["success"] is False
    assert "time budget" in str(result.get("error", "")).lower()
