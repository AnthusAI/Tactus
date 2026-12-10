import json
import textwrap

import pytest
from typer.testing import CliRunner

from tactus.cli.app import app

DESK_SOURCE = textwrap.dedent("""
    Inbox { sources = {"email"} }

    On.event "urgent" {
        source = "email",
        when = all_of(
            contains_any_ignoring_case("subject", {"chargeback", "urgent"}),
            never(ends_with_ignoring_case("from", "@example.com"))
        ),
        handle = function(event)
            State.append("handled", "urgent")
        end
    }

    On.event "custom" {
        source = "email",
        when = function(event) return true end,
        handle = function(event)
            State.append("handled", "custom")
        end
    }

    Procedure { mode = "reactive" }
    """)


@pytest.fixture
def desk_file(tmp_path):
    desk_path = tmp_path / "desk.tac"
    desk_path.write_text(DESK_SOURCE)
    return desk_path


def _event_file(tmp_path, **fields):
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps({"source": "email", "id": "m-1", **fields}))
    return event_path


def test_inbox_show_prints_trees_and_marks_custom_functions(desk_file):
    result = CliRunner().invoke(app, ["inbox", "show", str(desk_file)])
    assert result.exit_code == 0, result.output
    assert 'On.event "urgent" (source: email)' in result.output
    assert 'subject contains any of "chargeback", "urgent" (ignoring case)' in result.output
    assert "never:" in result.output
    assert 'from ends with "@example.com" (ignoring case)' in result.output
    custom_section = result.output.split('On.event "custom"')[1]
    assert "custom function (uninspectable)" in custom_section


def test_inbox_show_json_serializes_the_matchers(desk_file):
    result = CliRunner().invoke(app, ["inbox", "show", str(desk_file), "--json"])
    rules = json.loads(result.output)
    assert rules[0]["matcher"]["op"] == "all_of"
    assert rules[1] == {
        "rule": "custom",
        "source": "email",
        "condition_kind": "function",
        "matcher": None,
    }


def test_inbox_test_reports_matches_and_leaves_without_running_handlers(desk_file, tmp_path):
    event_path = _event_file(tmp_path, subject="URGENT payment", **{"from": "x@other.org"})
    result = CliRunner().invoke(
        app, ["inbox", "test", str(desk_file), "--event", str(event_path), "--dry-run"]
    )
    assert result.exit_code == 0, result.output
    assert "urgent: MATCH" in result.output
    assert 'subject contains any of "chargeback", "urgent" (ignoring case): true' in result.output
    assert "custom function condition" in result.output
    assert "Matched rules: urgent, custom" in result.output


def test_inbox_test_reports_a_miss(desk_file, tmp_path):
    event_path = _event_file(tmp_path, subject="Urgent", **{"from": "boss@example.com"})
    result = CliRunner().invoke(app, ["inbox", "test", str(desk_file), "--event", str(event_path)])
    assert "urgent: no match" in result.output
    assert "Matched rules: custom" in result.output


def test_inbox_test_json_output(desk_file, tmp_path):
    event_path = _event_file(tmp_path, subject="chargeback", **{"from": "a@b.org"})
    result = CliRunner().invoke(
        app, ["inbox", "test", str(desk_file), "--event", str(event_path), "--json"]
    )
    verdicts = {item["rule"]: item["matched"] for item in json.loads(result.output)}
    assert verdicts == {"urgent": True, "custom": True}


def test_inbox_commands_fail_with_the_eager_comparison_message(tmp_path):
    broken_path = tmp_path / "broken.tac"
    broken_path.write_text(
        DESK_SOURCE.replace(
            "when = function(event) return true end", 'when = event.kind == "refund"'
        )
    )
    result = CliRunner().invoke(app, ["inbox", "show", str(broken_path)])
    assert result.exit_code == 1
    assert "Lua == is evaluated eagerly" in result.output
