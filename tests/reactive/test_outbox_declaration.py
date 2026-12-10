import pytest

from tactus.reactive.duration_text import parse_duration_seconds
from tactus.validation.validator import TactusValidator, ValidationMode

DECLARATION = """
Inbox {{ sources = {{"email"}} }}
{outbox}
On.event "any" {{ source = "email", handle = function(event) end }}
Procedure {{ mode = "reactive" }}
"""


def validate(outbox_declaration: str):
    return TactusValidator().validate(
        DECLARATION.format(outbox=outbox_declaration), ValidationMode.FULL
    )


def test_a_paced_outbox_declaration_validates():
    result = validate('Outbox { channels = { email = {pace = "1m"}, chat = {} } }')
    assert result.valid, result.errors
    assert result.registry.reactive_outbox_config["channels"]["email"] == {"pace": "1m"}


def test_a_bad_pace_is_a_load_time_error():
    result = validate('Outbox { channels = { email = {pace = "soon"} } }')
    assert not result.valid
    assert any("pace" in error.message for error in result.errors)


def test_an_outbox_without_channels_is_rejected():
    assert not validate("Outbox { }").valid


def test_two_outbox_declarations_are_rejected():
    two_outboxes = "Outbox { channels = { a = {} } }\nOutbox { channels = { b = {} } }"
    assert not validate(two_outboxes).valid


@pytest.mark.parametrize(
    "duration_text,seconds",
    [("500ms", 0.5), ("30s", 30), ("1m", 60), ("2h", 7200), ("1d", 86400), (15, 15.0)],
)
def test_durations_parse(duration_text, seconds):
    assert parse_duration_seconds(duration_text) == seconds


@pytest.mark.parametrize("bad_duration", ["", "1 week", "m", "-5s", True, None])
def test_bad_durations_are_rejected(bad_duration):
    with pytest.raises(ValueError):
        parse_duration_seconds(bad_duration)
