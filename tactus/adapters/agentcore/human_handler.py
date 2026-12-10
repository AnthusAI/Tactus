"""Human.* interactions that suspend the run and resume on a later invocation.

The first time a procedure asks, the request is recorded and the run stops with a waiting
outcome. A later invocation of the same session carries the person's answer; the procedure
is replayed from its stored checkpoints and the answer is returned to the waiting call. A
request with a timeout resolves to its default value once the timeout has passed.
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, Optional

from tactus.adapters.agentcore.host_records import (
    HUMAN_REQUEST_RECORD_TYPE,
    HUMAN_RESPONSE_RECORD_TYPE,
    HostRecordLog,
)
from tactus.core.exceptions import ProcedureWaitingForHuman
from tactus.protocols.models import HITLRequest, HITLResponse

HumanRequestNotifier = Callable[[Dict[str, Any]], None]


def request_identifier_for(procedure_id: str, checkpoint_position: int) -> str:
    return f"{procedure_id}:position{checkpoint_position}"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class AgentCoreHumanHandler:
    def __init__(
        self,
        host_records: HostRecordLog,
        *,
        notifiers: Iterable[HumanRequestNotifier] = (),
        clock: Callable[[], datetime] = utc_now,
    ):
        self._host_records = host_records
        self._notifiers = list(notifiers)
        self._clock = clock

    def pending_request(self, procedure_id: str, request_id: str) -> Optional[Dict[str, Any]]:
        matching = [
            record
            for record in self._host_records.load_records(procedure_id, HUMAN_REQUEST_RECORD_TYPE)
            if record["request_id"] == request_id
        ]
        return matching[-1] if matching else None

    def _response_for(self, procedure_id: str, request_id: str) -> Optional[Dict[str, Any]]:
        matching = [
            record
            for record in self._host_records.load_records(procedure_id, HUMAN_RESPONSE_RECORD_TYPE)
            if record["request_id"] == request_id
        ]
        return matching[0] if matching else None

    def check_pending_response(self, procedure_id: str, message_id: str) -> Optional[HITLResponse]:
        response_record = self._response_for(procedure_id, message_id)
        if response_record is None:
            return None
        return HITLResponse(
            value=response_record["value"],
            responded_at=datetime.fromisoformat(response_record["responded_at"]),
            timed_out=False,
        )

    def cancel_pending_request(self, procedure_id: str, message_id: str) -> None:
        return None

    def request_interaction(
        self, procedure_id: str, request: HITLRequest, execution_context=None
    ) -> HITLResponse:
        request_id = request_identifier_for(procedure_id, execution_context.next_position())
        answered = self.check_pending_response(procedure_id, request_id)
        if answered is not None:
            return answered
        pending = self.pending_request(procedure_id, request_id)
        now = self._clock()
        if pending is None:
            pending = self._record_new_request(procedure_id, request_id, request, now)
        expires_at = pending.get("expires_at")
        if expires_at and now >= datetime.fromisoformat(expires_at):
            return HITLResponse(value=request.default_value, responded_at=now, timed_out=True)
        raise ProcedureWaitingForHuman(procedure_id, request_id)

    def _record_new_request(
        self, procedure_id: str, request_id: str, request: HITLRequest, now: datetime
    ) -> Dict[str, Any]:
        expires_at = (
            (now + timedelta(seconds=request.timeout_seconds)).isoformat()
            if request.timeout_seconds
            else None
        )
        record = {
            "request_id": request_id,
            "request_type": request.request_type,
            "message": request.message,
            "options": request.options,
            "timeout_seconds": request.timeout_seconds,
            "expires_at": expires_at,
            "created_at": now.isoformat(),
        }
        self._host_records.append_record(procedure_id, HUMAN_REQUEST_RECORD_TYPE, record)
        for notifier in self._notifiers:
            notifier(record)
        return record
