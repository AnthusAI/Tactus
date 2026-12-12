"""Creates, invokes and deletes the AgentCore resources a packaged procedure needs.

Everything is created with a name starting with `tactus_agentcore_` and the tag
purpose=tactus-agentcore, which is what the least-privilege deployer role in
docs/agentcore-iam allows. A deployment record lists what was created, so that a later
call can delete exactly those resources.
"""

import json
import secrets
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from tactus.adapters.agentcore.tick_scheduler import (
    SCHEDULE_GROUP_DEFAULT,
    TickScheduleError,
    create_tick_schedule,
    set_tick_schedules_state,
    tick_schedule_name_for,
    validate_tick_settings,
)

NAME_PREFIX = "tactus_agentcore_"
TAG_KEY = "purpose"
TAG_VALUE = "tactus-agentcore"
MAXIMUM_NAME_LENGTH = 48
READY_STATUS = "READY"
IN_PROGRESS_STATUSES = ("CREATING", "UPDATING")
DEFAULT_MEMORY_EXPIRY_DAYS = 7
ARCHITECTURE_API_NAMES = {"arm64": "ARM64", "x86_64": "X86_64"}
INVOKE_READ_TIMEOUT_SECONDS = 900


class DeploymentError(RuntimeError):
    pass


@dataclass
class DeploymentRecord:
    region: str
    name: str
    architecture: str
    bucket: Optional[str] = None
    bucket_created: bool = False
    code_key: Optional[str] = None
    memory_id: Optional[str] = None
    runtime_id: Optional[str] = None
    runtime_arn: Optional[str] = None
    resume_scheduling_enabled: bool = False
    procedure_path: Optional[str] = None
    created_schedule_names: List[str] = field(default_factory=list)
    log_groups_pending_deletion_for_runtime_id: Optional[str] = None

    def save(self, path: Path) -> None:
        Path(path).write_text(json.dumps(asdict(self), indent=2) + "\n")

    @staticmethod
    def load(path: Path) -> "DeploymentRecord":
        return DeploymentRecord(**json.loads(Path(path).read_text()))


def unique_name(label: str) -> str:
    cleaned = "".join(character if character.isalnum() else "_" for character in label)
    suffix = secrets.token_hex(3)
    return f"{NAME_PREFIX}{cleaned}"[: MAXIMUM_NAME_LENGTH - len(suffix) - 1] + f"_{suffix}"


ALREADY_GONE_ERROR_CODES = (
    "ResourceNotFoundException",
    "NoSuchBucket",
    "NoSuchKey",
    "BucketNotEmpty",
)
RESUME_SCHEDULE_NAME_PREFIX = "tactus-resume-"
RUNTIME_LOG_GROUP_PREFIX = "/aws/bedrock-agentcore/runtimes/"
ALREADY_DELETING_MESSAGE_MARKERS = ("Current status: DELETING", "transitional state DELETING")


def needs_no_further_deleting(error: Exception) -> bool:
    error_code = getattr(error, "response", {}).get("Error", {}).get("Code")
    if error_code in ALREADY_GONE_ERROR_CODES:
        return True
    return any(marker in str(error) for marker in ALREADY_DELETING_MESSAGE_MARKERS)


class AgentCoreDeployer:
    def __init__(
        self,
        region: str,
        *,
        control_client: Optional[Any] = None,
        data_client: Optional[Any] = None,
        storage_client: Optional[Any] = None,
        scheduler_client: Optional[Any] = None,
        logs_client: Optional[Any] = None,
        sleep=time.sleep,
        poll_seconds: float = 10.0,
        maximum_wait_seconds: float = 900.0,
        report: Callable[[str], None] = lambda message: None,
    ):
        if control_client is None or data_client is None or storage_client is None:
            import boto3
            from botocore.config import Config

            session = boto3.Session(region_name=region)
            control_client = control_client or session.client("bedrock-agentcore-control")
            # One attempt, with a read timeout as long as the longest synchronous invocation:
            # retrying an invocation would run the procedure's side effects again.
            data_client = data_client or session.client(
                "bedrock-agentcore",
                config=Config(
                    read_timeout=INVOKE_READ_TIMEOUT_SECONDS, retries={"total_max_attempts": 1}
                ),
            )
            storage_client = storage_client or session.client("s3")
        self._report = report
        self._region = region
        self._control = control_client
        self._data = data_client
        self._storage = storage_client
        self._scheduler = scheduler_client
        self._logs = logs_client
        self._session_for_lazy_clients = None
        self._sleep = sleep
        self._poll_seconds = poll_seconds
        self._maximum_wait_seconds = maximum_wait_seconds

    def deploy(
        self,
        package_path: Path,
        procedure_path_in_package: str,
        *,
        architecture: str,
        runtime_role_arn: str,
        bucket: str,
        label: str = "procedure",
        scheduler_role_arn: Optional[str] = None,
        memory_expiry_days: int = DEFAULT_MEMORY_EXPIRY_DAYS,
        extra_environment: Optional[Dict[str, str]] = None,
        tick_every_minutes: Optional[int] = None,
        tick_session_id: Optional[str] = None,
    ) -> DeploymentRecord:
        if tick_every_minutes is not None or tick_session_id is not None:
            if tick_every_minutes is None or tick_session_id is None:
                raise DeploymentError(
                    "--tick-every-minutes and --tick-session-id must be given together"
                )
            if not scheduler_role_arn:
                raise DeploymentError("a tick schedule needs --scheduler-role")
            try:
                validate_tick_settings(tick_every_minutes, tick_session_id)
            except TickScheduleError as error:
                raise DeploymentError(str(error)) from error
        record = DeploymentRecord(
            region=self._region,
            name=unique_name(label),
            architecture=architecture,
            bucket=bucket,
            procedure_path=procedure_path_in_package,
        )
        tags = {TAG_KEY: TAG_VALUE}
        try:
            self._ensure_bucket(record, bucket)
            record.code_key = f"runtime/{record.name}.zip"
            self._report(f"Uploading the code to s3://{bucket}/{record.code_key}")
            self._storage.upload_file(str(package_path), bucket, record.code_key)
            self._report("Creating the memory (usually 2 to 3 minutes)")
            record.memory_id = self._create_memory(record.name, memory_expiry_days, tags)
            self._report(f"Creating the runtime {record.name} (usually 1 to 3 minutes)")
            environment = {
                "TACTUS_PROCEDURE_PATH": procedure_path_in_package,
                "TACTUS_AGENTCORE_MEMORY_ID": record.memory_id,
                "AWS_REGION": self._region,
                **(extra_environment or {}),
            }
            created = self._control.create_agent_runtime(
                **self._runtime_arguments(record, runtime_role_arn, environment),
                agentRuntimeName=record.name,
                tags=tags,
            )
            record.runtime_id = created["agentRuntimeId"]
            record.runtime_arn = created["agentRuntimeArn"]
            self._wait_for_runtime(record.runtime_id)
            environment["TACTUS_AGENTCORE_RUNTIME_ARN"] = record.runtime_arn
            if scheduler_role_arn:
                record.resume_scheduling_enabled = True
                environment["TACTUS_AGENTCORE_SCHEDULER_ROLE_ARN"] = scheduler_role_arn
            self._report("Giving the runtime its own ARN (usually 1 to 3 minutes)")
            self._control.update_agent_runtime(
                **self._runtime_arguments(record, runtime_role_arn, environment),
                agentRuntimeId=record.runtime_id,
            )
            self._wait_for_runtime(record.runtime_id)
            if tick_every_minutes is not None:
                self._report(f"Creating the tick schedule, every {tick_every_minutes} minutes")
                tick_name = tick_schedule_name_for(record.name)
                create_tick_schedule(
                    self._scheduler_client(),
                    schedule_name=tick_name,
                    runtime_arn=record.runtime_arn,
                    scheduler_role_arn=scheduler_role_arn,
                    tick_every_minutes=tick_every_minutes,
                    tick_session_id=tick_session_id,
                )
                record.created_schedule_names.append(tick_name)
        except Exception:
            self.destroy(record)
            raise
        return record

    def update_code(
        self,
        record: DeploymentRecord,
        package_path: Path,
        procedure_path_in_package: Optional[str] = None,
    ) -> DeploymentRecord:
        """Replace the code of a deployed runtime, keeping its memory, role and environment.

        Sessions that are already running keep the old code until they end; new sessions
        start on the new code.
        """
        if not (record.runtime_id and record.bucket):
            raise DeploymentError("the record lists no runtime to update")
        current = self._control.get_agent_runtime(agentRuntimeId=record.runtime_id)
        environment = dict(current.get("environmentVariables") or {})
        if procedure_path_in_package:
            environment["TACTUS_PROCEDURE_PATH"] = procedure_path_in_package
            record.procedure_path = procedure_path_in_package
        previous_code_key = record.code_key
        new_code_key = f"runtime/{record.name}-{secrets.token_hex(3)}.zip"
        self._report(f"Uploading the code to s3://{record.bucket}/{new_code_key}")
        self._storage.upload_file(str(package_path), record.bucket, new_code_key)
        record.code_key = new_code_key
        self._report(f"Updating the runtime {record.name} (usually 1 to 3 minutes)")
        self._control.update_agent_runtime(
            **self._runtime_arguments(record, current["roleArn"], environment),
            agentRuntimeId=record.runtime_id,
        )
        self._wait_for_runtime(record.runtime_id)
        if previous_code_key and previous_code_key != new_code_key:
            try:
                self._storage.delete_object(Bucket=record.bucket, Key=previous_code_key)
            except Exception as error:
                self._report(f"Could not delete the old code {previous_code_key}: {error}")
        return record

    def _runtime_arguments(
        self, record: DeploymentRecord, runtime_role_arn: str, environment: Dict[str, str]
    ) -> Dict[str, Any]:
        return {
            "agentRuntimeArtifact": {
                "codeConfiguration": {
                    "code": {"s3": {"bucket": record.bucket, "prefix": record.code_key}},
                    "runtime": "PYTHON_3_12",
                    "entryPoint": ["main.py"],
                }
            },
            "roleArn": runtime_role_arn,
            "networkConfiguration": {"networkMode": "PUBLIC"},
            "protocolConfiguration": {"serverProtocol": "HTTP"},
            "environmentVariables": environment,
            "cpuConfigurations": [{"architecture": ARCHITECTURE_API_NAMES[record.architecture]}],
        }

    def _ensure_bucket(self, record: DeploymentRecord, bucket: str) -> None:
        try:
            self._storage.head_bucket(Bucket=bucket)
            return
        except Exception:
            pass
        configuration = {} if self._region == "us-east-1" else {"LocationConstraint": self._region}
        arguments: Dict[str, Any] = {"Bucket": bucket}
        if configuration:
            arguments["CreateBucketConfiguration"] = configuration
        self._storage.create_bucket(**arguments)
        self._storage.put_bucket_tagging(
            Bucket=bucket, Tagging={"TagSet": [{"Key": TAG_KEY, "Value": TAG_VALUE}]}
        )
        record.bucket_created = True

    def _create_memory(self, name: str, expiry_days: int, tags: Dict[str, str]) -> str:
        memory_name = name.replace("tactus_agentcore_", "tactus_agentcore_mem_", 1)[
            :MAXIMUM_NAME_LENGTH
        ]
        memory_id = self._control.create_memory(
            name=memory_name, eventExpiryDuration=expiry_days, tags=tags
        )["memory"]["id"]
        self._wait(lambda: self._control.get_memory(memoryId=memory_id)["memory"]["status"])
        return memory_id

    def _wait_for_runtime(self, runtime_id: str) -> None:
        self._wait(lambda: self._control.get_agent_runtime(agentRuntimeId=runtime_id)["status"])

    def _wait(self, read_status) -> None:
        waited = 0.0
        while True:
            status = read_status()
            if status == READY_STATUS or status == "ACTIVE":
                return
            if status not in IN_PROGRESS_STATUSES:
                raise DeploymentError(f"resource reached status {status}")
            if waited >= self._maximum_wait_seconds:
                raise DeploymentError(f"resource still {status} after {waited:.0f} seconds")
            self._sleep(self._poll_seconds)
            waited += self._poll_seconds

    def _delete_bucket_if_ours_and_empty(self, bucket: str) -> None:
        listing = self._storage.list_objects_v2(Bucket=bucket, MaxKeys=1)
        if listing.get("KeyCount", 0) > 0:
            return
        try:
            tag_set = self._storage.get_bucket_tagging(Bucket=bucket).get("TagSet", [])
        except Exception as error:
            if getattr(error, "response", {}).get("Error", {}).get("Code") == "NoSuchTagSet":
                return
            raise
        if {"Key": TAG_KEY, "Value": TAG_VALUE} not in tag_set:
            return
        self._storage.delete_bucket(Bucket=bucket)

    def _scheduler_client(self) -> Any:
        if self._scheduler is None:
            import boto3

            self._scheduler = boto3.client("scheduler", region_name=self._region)
        return self._scheduler

    def _logs_client(self) -> Any:
        if self._logs is None:
            import boto3

            self._logs = boto3.client("logs", region_name=self._region)
        return self._logs

    def _delete_runtime_log_groups(self, runtime_id: str) -> None:
        client = self._logs_client()
        prefix = f"{RUNTIME_LOG_GROUP_PREFIX}{runtime_id}-"
        token: Optional[str] = None
        while True:
            arguments: Dict[str, Any] = {"logGroupNamePrefix": prefix}
            if token:
                arguments["nextToken"] = token
            page = client.describe_log_groups(**arguments)
            for log_group in page.get("logGroups", []):
                try:
                    client.delete_log_group(logGroupName=log_group["logGroupName"])
                except Exception as error:
                    if not needs_no_further_deleting(error):
                        raise
            token = page.get("nextToken")
            if not token:
                return

    def set_tick_schedules_state(self, record: DeploymentRecord, state: str) -> List[str]:
        return set_tick_schedules_state(
            self._scheduler_client(), record.created_schedule_names, state
        )

    def _delete_resume_schedules(self, runtime_arn: str) -> None:
        client = self._scheduler_client()
        token: Optional[str] = None
        while True:
            arguments: Dict[str, Any] = {"NamePrefix": RESUME_SCHEDULE_NAME_PREFIX}
            if token:
                arguments["NextToken"] = token
            page = client.list_schedules(**arguments)
            for summary in page.get("Schedules", []):
                name, group = summary["Name"], summary.get("GroupName", "default")
                detail = client.get_schedule(Name=name, GroupName=group)
                if runtime_arn in detail.get("Target", {}).get("Input", ""):
                    try:
                        client.delete_schedule(Name=name, GroupName=group)
                    except Exception as error:
                        if not needs_no_further_deleting(error):
                            raise
            token = page.get("NextToken")
            if not token:
                return

    def invoke(self, runtime_arn: str, session_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        response = self._data.invoke_agent_runtime(
            agentRuntimeArn=runtime_arn,
            runtimeSessionId=session_id,
            payload=json.dumps(payload).encode("utf-8"),
            contentType="application/json",
        )
        return json.loads(response["response"].read())

    def destroy(self, record: DeploymentRecord) -> None:
        failures: List[str] = []

        def attempt(description: str, action) -> bool:
            try:
                action()
            except Exception as error:
                if not needs_no_further_deleting(error):
                    failures.append(f"{description}: {error}")
                    return False
            return True

        def delete_tick_schedule(schedule_name: str) -> None:
            self._scheduler_client().delete_schedule(
                Name=schedule_name, GroupName=SCHEDULE_GROUP_DEFAULT
            )

        def delete_log_groups() -> None:
            self._delete_runtime_log_groups(record.log_groups_pending_deletion_for_runtime_id)

        def delete_runtime() -> None:
            self._control.delete_agent_runtime(agentRuntimeId=record.runtime_id)

        def delete_memory() -> None:
            self._control.delete_memory(memoryId=record.memory_id)

        def delete_code() -> None:
            self._storage.delete_object(Bucket=record.bucket, Key=record.code_key)

        if (
            record.runtime_arn
            and record.resume_scheduling_enabled
            and not attempt(
                "delete resume schedules",
                lambda: self._delete_resume_schedules(record.runtime_arn),
            )
        ):
            pass
        # Ticks go before the runtime, so none fires at a runtime that is being deleted.
        for schedule_name in list(record.created_schedule_names):
            if attempt(
                f"delete tick schedule {schedule_name}",
                lambda name=schedule_name: delete_tick_schedule(name),
            ):
                record.created_schedule_names.remove(schedule_name)
        # Each resource is forgotten as soon as it is deleted, so a record saved after a
        # partial failure lists only what is left and a second destroy does not ask again.
        if record.runtime_id and attempt("delete runtime", delete_runtime):
            record.log_groups_pending_deletion_for_runtime_id = record.runtime_id
            record.runtime_id = None
        if record.log_groups_pending_deletion_for_runtime_id and attempt(
            "delete runtime log groups", delete_log_groups
        ):
            record.log_groups_pending_deletion_for_runtime_id = None
        if record.memory_id and attempt("delete memory", delete_memory):
            record.memory_id = None
        if record.bucket and record.code_key and attempt("delete code", delete_code):
            record.code_key = None
        # Only the deployment that created the bucket may delete it, and only when it is empty.
        # Other deployments that share a bucket they found keep it.
        if (
            record.bucket
            and record.bucket_created
            and attempt(
                "delete empty bucket", lambda: self._delete_bucket_if_ours_and_empty(record.bucket)
            )
        ):
            record.bucket = None
        if failures:
            raise DeploymentError("; ".join(failures))
