"""Tells whether a procedure can be hosted on AgentCore Runtime.

A reactive procedure (`Procedure { mode = "reactive" }`) waits in one process for events from a
front door. AgentCore Runtime has no such front door: every invocation is one request with one
answer. Hosting one would leave every invocation waiting until the client times out, so the
adapter refuses it at once and says what to do instead.
"""

from typing import Optional

REACTIVE_PROCEDURE_REFUSAL = (
    'This is a reactive procedure (Procedure {{ mode = "reactive" }}), which AgentCore Runtime '
    "cannot host: it waits in one process for events, and an AgentCore invocation is a single "
    "request. Write the agent as an ordinary procedure that handles one event per run and deploy "
    "it with --short-run-session (see docs/REACTIVE_AGENTS.md), or run the reactive procedure "
    "with `tactus run --reactive` or on Lambda (docs/REACTIVE_PROCEDURES.md). File: {name}"
)


def procedure_mode_of(source: str) -> Optional[str]:
    """The declared mode ("standard" or "reactive"), or None when the file does not validate."""
    from tactus.validation.validator import TactusValidator

    validation = TactusValidator().validate(source)
    registry = getattr(validation, "registry", None)
    if registry is None:
        return None
    return getattr(registry, "procedure_mode", "standard")


def reactive_procedure_refusal(source: str, name: str) -> Optional[str]:
    """The refusal message when the source is a reactive procedure, otherwise None."""
    if procedure_mode_of(source) == "reactive":
        return REACTIVE_PROCEDURE_REFUSAL.format(name=name)
    return None
