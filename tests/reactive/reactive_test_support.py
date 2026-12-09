"""Shared helpers for reactive procedure tests."""

import datetime
from typing import Any

from tactus.core.exceptions import ProcedureWaitingForHuman
from tactus.protocols.models import HITLResponse

TWO_RULE_SOURCE = """
Inbox { sources = {"email", "heartbeat"} }

On.event "urgent_first" {
    source = "email",
    when = function(event) return event.subject == "urgent" end,
    handle = function(event)
        State.append("handled_by", "urgent_first:" .. event.id)
        return Stop
    end
}

On.event "every_email" {
    source = "email",
    handle = function(event)
        State.append("handled_by", "every_email:" .. event.id)
    end
}

Procedure { mode = "reactive" }
"""

TOOL_AND_CHECKPOINT_SOURCE = """
Inbox { sources = {"email"} }

echo_subject = Tool {
    description = "Echo a subject",
    input = { text = field.string{required = true} },
    function(args) return args.text end
}

On.event "work" {
    source = "email",
    handle = function(event)
        local doubled_length = checkpoint(function() return #event.subject * 2 end)
        echo_subject({text = event.subject})
        State.set("last_length", doubled_length)
    end
}

Procedure { mode = "reactive" }
"""

APPROVAL_SOURCE = """
Inbox { sources = {"email"} }

On.event "needs_approval" {
    source = "email",
    handle = function(event)
        local approved = Human.approve({message = "Approve " .. event.id .. "?"})
        State.append("approvals", event.id .. ":" .. tostring(approved))
    end
}

Procedure { mode = "reactive" }
"""


class ApprovalPausesOnceHandler:
    """Raises the pause signal for the first request, then approves every request."""

    def __init__(self) -> None:
        self.request_count = 0

    def request_interaction(self, procedure_id, request, execution_context=None):
        self.request_count += 1
        if self.request_count == 1:
            raise ProcedureWaitingForHuman(procedure_id, "pending-message")
        return HITLResponse(value=True, responded_at=datetime.datetime.now(datetime.timezone.utc))

    def check_pending_response(self, procedure_id: str, message_id: str) -> Any:
        return None

    def cancel_pending_request(self, procedure_id: str, message_id: str) -> None:
        return None


def email_event(event_id: str, subject: str) -> dict[str, Any]:
    return {"source": "email", "id": event_id, "subject": subject}
