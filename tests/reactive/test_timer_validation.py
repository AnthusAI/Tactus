import pytest

from tactus.validation.validator import TactusValidator, ValidationMode

PROCEDURE_TAIL = 'Procedure { mode = "reactive" }'


def validate_source(rule_text):
    source = f'Inbox {{ sources = {{"heartbeat"}} }}\n{rule_text}\n{PROCEDURE_TAIL}\n'
    return TactusValidator().validate(source, ValidationMode.FULL)


def error_messages(validation_result):
    return [error.message for error in validation_result.errors]


def test_a_correct_timer_and_silence_pass_validation():
    result = validate_source("""
On.timer "digest" {
    every = "1d", at = "08:00", timezone = "America/Los_Angeles",
    handle = function(timer) end
}
On.silence "quiet" { source = "heartbeat", after = "15m", handle = function(silence) end }
""")
    assert result.valid, error_messages(result)
    assert [rule["name"] for rule in result.registry.reactive_timer_rules] == ["digest"]
    assert [rule["name"] for rule in result.registry.reactive_silence_rules] == ["quiet"]


@pytest.mark.parametrize(
    "rule_text, expected_fragment",
    [
        ('On.timer "t" { every = "often", handle = function(timer) end }', "invalid every"),
        ('On.timer "t" { every = "1d", at = "8:00", handle = function(timer) end }', "invalid at"),
        (
            'On.timer "t" { every = "1d", at = "08:00", timezone = "Mars/Base", handle = function(timer) end }',
            "Unknown time zone",
        ),
        ('On.timer "t" { handle = function(timer) end }', "requires every"),
        (
            'On.silence "s" { source = "heartbeat", after = "soon", handle = function(silence) end }',
            "invalid after",
        ),
        (
            'On.silence "s" { source = "elsewhere", after = "1m", handle = function(silence) end }',
            "not in Inbox sources",
        ),
    ],
)
def test_bad_schedule_declarations_are_reported_by_validation(rule_text, expected_fragment):
    result = validate_source(rule_text)
    assert not result.valid
    assert any(expected_fragment in message for message in error_messages(result)), error_messages(
        result
    )


def test_duplicate_timer_names_are_reported():
    result = validate_source("""
On.timer "t" { every = "1h", handle = function(timer) end }
On.timer "t" { every = "2h", handle = function(timer) end }
""")
    assert any("declared more than once" in message for message in error_messages(result))


def test_a_timer_without_reactive_mode_is_reported():
    source = 'On.timer "t" { every = "1h", handle = function(timer) end }\n'
    result = TactusValidator().validate(source, ValidationMode.FULL)
    assert any("require" in message for message in error_messages(result))
