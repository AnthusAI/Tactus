from typer.testing import CliRunner

from tactus.cli.app import app

DESK = """
Inbox { sources = {"chat"}, dedupe_by = "id" }
Outbox { channels = { chat = {} } }

On.event "answer" {
    source = "chat",
    handle = function(event)
        Outbox.send{ id = "reply-" .. event.id, channel = "chat", to = event.from, body = "hi" }
    end
}

Procedure { mode = "reactive" }
"""

NO_SENDS = """
@id("baseline")
permit (principal, action, resource);

@id("no_sends")
forbid (principal, action == Tactus::Action::"outbox.send", resource);
"""

EVENT = '{"source":"chat","id":"1","from":"a@example.org","text":"x"}\n'


def run_desk(tmp_path, *extra_arguments):
    (tmp_path / "desk.tac").write_text(DESK)
    (tmp_path / "no_sends.dw").write_text(NO_SENDS)
    outbound = tmp_path / "outbound.jsonl"
    result = CliRunner().invoke(
        app,
        [
            "run",
            str(tmp_path / "desk.tac"),
            "--reactive",
            "--events",
            "-",
            "--outbound-file",
            str(outbound),
            *extra_arguments,
        ],
        input=EVENT,
    )
    return result, (outbound.read_text() if outbound.exists() else "")


def test_a_reactive_run_applies_the_operator_policy_given_with_policy(tmp_path):
    allowed_result, allowed_outbound = run_desk(tmp_path)
    assert "reply-1" in allowed_outbound, allowed_result.output
    (tmp_path / "outbound.jsonl").unlink()
    denied_result, denied_outbound = run_desk(
        tmp_path, "--policy", str(tmp_path / "no_sends.dw")
    )
    assert "reply-1" not in denied_outbound, denied_result.output
