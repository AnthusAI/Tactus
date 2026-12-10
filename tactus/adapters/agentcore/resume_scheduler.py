"""Schedules a later invocation of a runtime session, for timers and request timeouts."""

import json
from datetime import datetime, timezone
from typing import Any, Optional, Protocol

SCHEDULE_GROUP_DEFAULT = "default"


class ResumeScheduler(Protocol):
    def schedule_resume(self, runtime_session_id: str, resume_at: datetime) -> None:
        return None


class EventBridgeResumeScheduler:
    """One-time EventBridge Scheduler schedules that invoke the runtime session.

    The Scheduler universal target needs the payload as raw JSON text, not base64.
    """

    def __init__(
        self,
        runtime_arn: str,
        scheduler_role_arn: str,
        *,
        client: Optional[Any] = None,
        region_name: Optional[str] = None,
        group_name: str = SCHEDULE_GROUP_DEFAULT,
    ):
        if client is None:
            import boto3

            client = boto3.client("scheduler", region_name=region_name)
        self._runtime_arn = runtime_arn
        self._scheduler_role_arn = scheduler_role_arn
        self._client = client
        self._group_name = group_name

    def schedule_resume(self, runtime_session_id: str, resume_at: datetime) -> None:
        resume_at_utc = resume_at.astimezone(timezone.utc)
        schedule_name = f"tactus-resume-{runtime_session_id}-{int(resume_at_utc.timestamp())}"[:64]
        self._client.create_schedule(
            Name=schedule_name,
            GroupName=self._group_name,
            ScheduleExpression=f"at({resume_at_utc.strftime('%Y-%m-%dT%H:%M:%S')})",
            ScheduleExpressionTimezone="UTC",
            FlexibleTimeWindow={"Mode": "OFF"},
            ActionAfterCompletion="DELETE",
            Target={
                "Arn": "arn:aws:scheduler:::aws-sdk:bedrockagentcore:invokeAgentRuntime",
                "RoleArn": self._scheduler_role_arn,
                "Input": json.dumps(
                    {
                        "AgentRuntimeArn": self._runtime_arn,
                        "RuntimeSessionId": runtime_session_id,
                        "ContentType": "application/json",
                        "Payload": json.dumps({"resume": []}),
                    }
                ),
                "RetryPolicy": {"MaximumRetryAttempts": 2},
            },
        )
