"""The live objects behind the Lua names Inbox.archived and Outbox.send."""

from typing import Any, Callable, Optional

from tactus.reactive.rule_condition_guard import refuse_while_evaluating_rule_condition


class ReactiveLuaBinding:
    """Connects the Lua-facing Inbox and Outbox namespaces to the running session."""

    def __init__(self) -> None:
        self.session_state: Optional[Any] = None
        self.convert_to_lua: Callable[[Any], Any] = lambda value: value

    def archived_events_for_lua(self, since: Any, source: Any = None) -> Any:
        if self.session_state is None:
            raise RuntimeError("Inbox.archived is only available while a reactive procedure runs")
        return self.convert_to_lua(self.session_state.inbox.archived(since=since, source=source))

    def send_outbound_message(self, message: dict[str, Any]) -> bool:
        refuse_while_evaluating_rule_condition("Outbox.send")
        if self.session_state is None or self.session_state.outbox_dispatcher is None:
            raise RuntimeError("Outbox.send is only available while a reactive procedure runs")
        return self.session_state.outbox_dispatcher.send(message)
