from pathlib import Path

from tactus.adapters.agentcore.invocation_handler import create_invocation_handler

COUNTING_PROCEDURE = """
Procedure {
    input = { text = field.string{required = true} },
    output = { runs = field.number{required = true} },
    function(input)
        State.increment("runs")
        return { runs = State.get("runs") }
    end
}
"""


def test_each_invocation_of_a_session_is_a_short_run_when_the_option_is_set(tmp_path):
    procedure_path = tmp_path / "counting.tac"
    procedure_path.write_text(COUNTING_PROCEDURE)
    handler = create_invocation_handler(
        procedure_path,
        runtime_options={"short_run_session": True},
    )
    first = handler.invoke({"input": {"text": "one"}}, "session-a")
    second = handler.invoke({"input": {"text": "two"}}, "session-a")
    other = handler.invoke({"input": {"text": "one"}}, "session-b")
    assert [first["status"], second["status"]] == ["COMPLETED", "COMPLETED"]
    assert second["result"]["runs"] == 2
    assert other["result"]["runs"] == 1


def test_the_runtime_stamps_the_time_into_the_input_when_the_invocation_has_none(tmp_path):
    from datetime import datetime, timezone

    procedure_path = tmp_path / "clock.tac"
    procedure_path.write_text(
        """
Procedure {
    input = { now_epoch = field.number{required = true}, kind = field.string{default = "tick"} },
    output = { seen = field.number{required = true} },
    function(input)
        return { seen = input.now_epoch }
    end
}
"""
    )
    handler = create_invocation_handler(
        procedure_path,
        runtime_options={"short_run_session": True},
        clock=lambda: datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
        clock_input_name="now_epoch",
    )
    scheduled_tick = handler.invoke({"input": {"kind": "tick"}}, "session-a")
    explicit_time = handler.invoke({"input": {"kind": "tick", "now_epoch": 5}}, "session-a")
    assert scheduled_tick["result"]["seen"] == int(datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc).timestamp())
    assert explicit_time["result"]["seen"] == 5
