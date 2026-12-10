import json

from aws_durable_execution_sdk_python import DurableContext, durable_execution

from tactus.core.execution_context import BaseExecutionContext
from tests.adapters.aws_durable.support import (
    ApprovalAnswerer,
    build_handler,
    run_answering_approvals,
)

AWAIT_CHILDREN_PROCEDURE = """
Procedure {
    input = { mode = field.string{required = true} },
    output = { snapshots = field.array{required = true} },
    function(input)
        local resolution = Procedure.await_children({
            mode = input.mode,
            children = {
                { id = "child-fast", payload = { value = 3 } },
                { id = "child-slow" },
                { id = "child-broken" },
            },
        })
        return { snapshots = resolution.children }
    end
}
"""


@durable_execution
def fast_child(event, context: DurableContext):
    return {"doubled": event["value"] * 2}


@durable_execution
def slow_child(event, context: DurableContext):
    context.create_callback(name="never answered").result()
    return {"never": "reached"}


@durable_execution
def broken_child(event, context: DurableContext):
    raise RuntimeError("child exploded")


def run_await_children(mode, registered_functions):
    answerer = ApprovalAnswerer()
    handler = build_handler(AWAIT_CHILDREN_PROCEDURE, operation_registry=answerer.registry())
    return run_answering_approvals(
        handler, answerer, {"mode": mode}, registered_functions=registered_functions
    )


def snapshots_of(result):
    return json.loads(result.result)["snapshots"]


def test_all_mode_waits_for_every_child_and_returns_normalized_snapshots():
    result = run_await_children(
        "all",
        {"child-fast": fast_child, "child-slow": fast_child, "child-broken": broken_child},
    )

    assert result.status.value == "SUCCEEDED", result.error
    snapshots = snapshots_of(result)
    assert [snapshot["id"] for snapshot in snapshots] == [
        "child-fast",
        "child-slow",
        "child-broken",
    ]
    assert all(snapshot["terminal"] is True for snapshot in snapshots)
    assert snapshots[0]["status"] == "succeeded"
    assert snapshots[0]["result"] == {"doubled": 6}
    assert snapshots[2]["status"] == "failed"
    assert "child exploded" in snapshots[2]["error"]
    request = {"children": [{"id": snapshot["id"]} for snapshot in snapshots], "mode": "all"}
    assert (
        BaseExecutionContext._normalize_child_wait_resolution(
            request, {"children": snapshots, "complete": True}
        )
        == snapshots
    )


def test_any_mode_returns_when_one_child_is_terminal_and_leaves_the_others_pending():
    result = run_await_children(
        "any",
        {"child-fast": fast_child, "child-slow": slow_child, "child-broken": slow_child},
    )

    assert result.status.value == "SUCCEEDED", result.error
    snapshots = snapshots_of(result)
    assert [snapshot["id"] for snapshot in snapshots] == [
        "child-fast",
        "child-slow",
        "child-broken",
    ]
    assert snapshots[0]["terminal"] is True
    assert snapshots[0]["result"] == {"doubled": 6}
    assert [snapshot["terminal"] for snapshot in snapshots[1:]] == [False, False]
    assert [snapshot["status"] for snapshot in snapshots[1:]] == ["pending", "pending"]
    assert any(snapshot["terminal"] for snapshot in snapshots)
