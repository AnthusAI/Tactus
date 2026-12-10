"""Static checks of On.timer and On.silence declarations read from source text."""

from typing import Any, Callable

TIMER_DECLARATION = "On.timer"


def register_schedule_rule_declaration(
    declaration_name: str,
    call_arguments: list[Any],
    registry_builder: Any,
    record_error: Callable[..., None],
) -> None:
    rule_name = call_arguments[0] if call_arguments else None
    rule_config = call_arguments[1] if len(call_arguments) > 1 else None
    if not isinstance(rule_name, str) or not isinstance(rule_config, dict):
        record_error(
            f'{declaration_name} requires a rule name and a table: {declaration_name} "name" {{ ... }}.',
            declaration=declaration_name,
        )
        return
    if declaration_name == TIMER_DECLARATION:
        registry_builder.register_reactive_timer_rule(
            {
                "name": rule_name,
                "configuration": {
                    field_name: field_value
                    for field_name, field_value in rule_config.items()
                    if field_name != "handle"
                },
                "handle": None,
            }
        )
    else:
        registry_builder.register_reactive_silence_rule(
            {
                "name": rule_name,
                "source": rule_config.get("source"),
                "after": rule_config.get("after"),
                "when": None,
                "handle": None,
            }
        )
