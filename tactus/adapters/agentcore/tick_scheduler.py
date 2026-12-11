"""A recurring EventBridge Scheduler schedule that sends a tick to one runtime session.

Its name prefix differs from the resume schedules' prefix, so cleaning up one kind never
deletes the other. The Scheduler universal target needs the payload as raw JSON text, not
base64.
"""

import json
from typing import Any, Dict, List

TICK_SCHEDULE_NAME_PREFIX = "tactus-tick-"
SCHEDULE_GROUP_DEFAULT = "default"
MINIMUM_SESSION_ID_LENGTH = 33
MAXIMUM_SCHEDULE_NAME_LENGTH = 64
INVOKE_AGENT_RUNTIME_TARGET_ARN = "arn:aws:scheduler:::aws-sdk:bedrockagentcore:invokeAgentRuntime"
TICK_PAYLOAD = {"input": {"kind": "tick"}}
ENABLED_STATE = "ENABLED"
DISABLED_STATE = "DISABLED"
UPDATABLE_SCHEDULE_FIELDS = (
    "Description",
    "EndDate",
    "FlexibleTimeWindow",
    "GroupName",
    "KmsKeyArn",
    "Name",
    "ScheduleExpression",
    "ScheduleExpressionTimezone",
    "StartDate",
    "State",
    "Target",
    "ActionAfterCompletion",
)


class TickScheduleError(ValueError):
    pass


def tick_schedule_name_for(deployment_name: str) -> str:
    return f"{TICK_SCHEDULE_NAME_PREFIX}{deployment_name}"[:MAXIMUM_SCHEDULE_NAME_LENGTH]


def validate_tick_settings(tick_every_minutes: int, tick_session_id: str) -> None:
    if tick_every_minutes < 1:
        raise TickScheduleError("--tick-every-minutes must be at least 1")
    if len(tick_session_id) < MINIMUM_SESSION_ID_LENGTH:
        raise TickScheduleError(
            f"--tick-session-id must be at least {MINIMUM_SESSION_ID_LENGTH} characters "
            "long, which AgentCore requires of a runtime session id"
        )


def rate_expression_for(tick_every_minutes: int) -> str:
    unit = "minute" if tick_every_minutes == 1 else "minutes"
    return f"rate({tick_every_minutes} {unit})"


def create_tick_schedule(
    scheduler_client: Any,
    *,
    schedule_name: str,
    runtime_arn: str,
    scheduler_role_arn: str,
    tick_every_minutes: int,
    tick_session_id: str,
    group_name: str = SCHEDULE_GROUP_DEFAULT,
) -> None:
    validate_tick_settings(tick_every_minutes, tick_session_id)
    scheduler_client.create_schedule(
        Name=schedule_name,
        GroupName=group_name,
        ScheduleExpression=rate_expression_for(tick_every_minutes),
        FlexibleTimeWindow={"Mode": "OFF"},
        State=ENABLED_STATE,
        Target={
            "Arn": INVOKE_AGENT_RUNTIME_TARGET_ARN,
            "RoleArn": scheduler_role_arn,
            "Input": json.dumps(
                {
                    "AgentRuntimeArn": runtime_arn,
                    "RuntimeSessionId": tick_session_id,
                    "ContentType": "application/json",
                    "Payload": json.dumps(TICK_PAYLOAD),
                }
            ),
            "RetryPolicy": {"MaximumRetryAttempts": 0},
        },
    )


def set_tick_schedules_state(
    scheduler_client: Any,
    schedule_names: List[str],
    state: str,
    group_name: str = SCHEDULE_GROUP_DEFAULT,
) -> List[str]:
    changed: List[str] = []
    for schedule_name in schedule_names:
        if not schedule_name.startswith(TICK_SCHEDULE_NAME_PREFIX):
            continue
        current = scheduler_client.get_schedule(Name=schedule_name, GroupName=group_name)
        update: Dict[str, Any] = {
            field: current[field] for field in UPDATABLE_SCHEDULE_FIELDS if field in current
        }
        update["State"] = state
        scheduler_client.update_schedule(**update)
        changed.append(schedule_name)
    return changed
