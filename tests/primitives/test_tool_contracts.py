import pytest

from tactus.core.mocking import MockManager, set_current_mock_manager
from tactus.primitives.tool_handle import ToolHandle


@pytest.fixture(autouse=True)
def clear_current_mock_manager():
    set_current_mock_manager(None)
    yield
    set_current_mock_manager(None)


def build_adding_handle(calls):
    def add(args):
        calls.append(args)
        return args["a"] + args["b"]

    return ToolHandle(
        "add",
        add,
        input_schema={
            "a": {"type": "number", "required": True},
            "b": {"type": "number", "required": True},
        },
    )


def test_direct_call_with_wrong_argument_type_is_rejected_before_the_function_runs():
    calls = []
    handle = build_adding_handle(calls)
    with pytest.raises(ValueError, match="Tool 'add' called with invalid input.*Input 'a'"):
        handle.call({"a": "x", "b": 2})
    assert calls == []


def test_direct_call_missing_required_argument_is_rejected():
    handle = build_adding_handle([])
    with pytest.raises(ValueError, match="Missing required input 'b'"):
        handle.call({"a": 1})


def test_direct_call_with_valid_arguments_runs_the_function():
    assert build_adding_handle([]).call({"a": 1, "b": 2}) == 3


def test_handle_without_input_schema_accepts_anything():
    handle = ToolHandle("echo", lambda args: args)
    assert handle.call({"anything": object}) == {"anything": object}


def test_active_mock_answers_direct_call_instead_of_the_real_function():
    calls = []
    handle = build_adding_handle(calls)
    manager = MockManager()
    manager.register_mock("add", {"output": 99})
    manager.enable_mock("add")
    set_current_mock_manager(manager)

    assert handle.call({"a": 1, "b": 2}) == 99
    assert calls == []
    assert manager.call_counts["add"] == 1


def test_mock_for_other_tool_leaves_real_function_running():
    handle = build_adding_handle([])
    manager = MockManager()
    manager.register_mock("other", {"output": 1})
    manager.enable_mock("other")
    set_current_mock_manager(manager)
    assert handle.call({"a": 1, "b": 2}) == 3
