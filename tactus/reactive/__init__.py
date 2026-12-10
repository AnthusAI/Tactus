"""Reactive procedures: long-running procedures that handle events one at a time."""

import importlib as _importlib
from typing import Any as _Any

_LAZY_EXPORTS = {
    "EventInbox": ("tactus.reactive.event_inbox", "EventInbox"),
    "InMemoryEventInbox": ("tactus.reactive.event_inbox", "InMemoryEventInbox"),
    "MemoryInbox": ("tactus.reactive.event_inbox", "MemoryInbox"),
    "ReactiveEventLoop": ("tactus.reactive.event_loop", "ReactiveEventLoop"),
    "ReactiveEventRule": ("tactus.reactive.event_loop", "ReactiveEventRule"),
    "EventOutbox": ("tactus.reactive.event_outbox", "EventOutbox"),
    "MemoryOutbox": ("tactus.reactive.event_outbox", "MemoryOutbox"),
    "FileInbox": ("tactus.reactive.file_event_inbox", "FileInbox"),
    "FileOutbox": ("tactus.reactive.file_event_outbox", "FileOutbox"),
    "DispatchAuthorization": ("tactus.reactive.outbox_dispatcher", "DispatchAuthorization"),
    "OutboxDispatcher": ("tactus.reactive.outbox_dispatcher", "OutboxDispatcher"),
    "allow_every_outbox_dispatch": (
        "tactus.reactive.outbox_dispatcher",
        "allow_every_outbox_dispatch",
    ),
    "RunningReactiveProcedure": ("tactus.reactive.running_procedure", "RunningReactiveProcedure"),
    "start": ("tactus.reactive.running_procedure", "start"),
}


def __getattr__(exported_name: str) -> _Any:
    target = _LAZY_EXPORTS.get(exported_name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {exported_name!r}")
    module_name, attribute_name = target
    exported_value = getattr(_importlib.import_module(module_name), attribute_name)
    globals()[exported_name] = exported_value
    return exported_value


def __dir__() -> list:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))


__all__ = [
    "DispatchAuthorization",
    "EventInbox",
    "EventOutbox",
    "FileInbox",
    "FileOutbox",
    "InMemoryEventInbox",
    "MemoryInbox",
    "MemoryOutbox",
    "OutboxDispatcher",
    "ReactiveEventLoop",
    "ReactiveEventRule",
    "RunningReactiveProcedure",
    "allow_every_outbox_dispatch",
    "start",
]
