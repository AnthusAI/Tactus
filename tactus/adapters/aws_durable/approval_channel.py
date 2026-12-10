"""Where a durable callback's id and action metadata are sent so a person can answer it.

The adapter only creates the notice and hands it to an ApprovalDispatcher. Delivery to a
specific service (an HTTP endpoint, a chat message, a queue) belongs to handlers that the
deployment registers, so nothing here depends on an AWS notification service.
"""

import logging
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ApprovalNotice:
    """Everything an approval channel needs to present a request and complete its callback."""

    callback_id: str
    procedure_id: str
    step_name: str
    request_type: str
    message: str
    action_key: Optional[str] = None
    options: Optional[List[Dict[str, Any]]] = None
    response_schema: Optional[Dict[str, Any]] = None
    ui_schema: Optional[Dict[str, Any]] = None
    resource_refs: Optional[Any] = None
    preconditions: Optional[Any] = None
    expires_at: Optional[str] = None
    timeout_seconds: Optional[int] = None
    default_value: Any = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    execution_arn: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


ApprovalNoticeHandler = Callable[[ApprovalNotice], None]


class ApprovalDispatcher:
    """Logs each notice and then passes it to every registered handler.

    A handler that raises fails the dispatch, which fails the callback submitter so the
    execution does not wait on a request nobody was told about.
    """

    def __init__(self, handlers: Optional[List[ApprovalNoticeHandler]] = None):
        self.handlers: List[ApprovalNoticeHandler] = list(handlers or [])

    def add_handler(self, handler: ApprovalNoticeHandler) -> None:
        self.handlers.append(handler)

    def dispatch(self, notice: ApprovalNotice) -> None:
        logger.info(
            "Durable approval requested: execution=%s callback_id=%s action_key=%s type=%s "
            "message=%s",
            notice.execution_arn,
            notice.callback_id,
            notice.action_key,
            notice.request_type,
            notice.message,
        )
        for handler in self.handlers:
            handler(notice)
