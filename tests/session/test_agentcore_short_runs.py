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
