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
from typing import Any, Dict, List, Optional

NAME_PREFIX = "tactus_agentcore_"
TAG_KEY = "purpose"
TAG_VALUE = "tactus-agentcore"
MAXIMUM_NAME_LENGTH = 48
READY_STATUS = "READY"
IN_PROGRESS_STATUSES = ("CREATING", "UPDATING")
DEFAULT_MEMORY_EXPIRY_DAYS = 7
ARCHITECTURE_API_NAMES = {"arm64": "ARM64", "x86_64": "X86_64"}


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
    procedure_path: Optional[str] = None
    created_schedule_names: List[str] = field(default_factory=list)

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
        sleep=time.sleep,
        poll_seconds: float = 10.0,
        maximum_wait_seconds: float = 900.0,
    ):
        if control_client is None or data_client is None or storage_client is None:
            import boto3

            session = boto3.Session(region_name=region)
            control_client = control_client or session.client("bedrock-agentcore-control")
            data_client = data_client or session.client("bedrock-agentcore")
            storage_client = storage_client or session.client("s3")
        self._region = region
        self._control = control_client
        self._data = data_client
        self._storage = storage_client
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
    ) -> DeploymentRecord:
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
            self._storage.upload_file(str(package_path), bucket, record.code_key)
            record.memory_id = self._create_memory(record.name, memory_expiry_days, tags)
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
                environment["TACTUS_AGENTCORE_SCHEDULER_ROLE_ARN"] = scheduler_role_arn
            self._control.update_agent_runtime(
                **self._runtime_arguments(record, runtime_role_arn, environment),
                agentRuntimeId=record.runtime_id,
            )
            self._wait_for_runtime(record.runtime_id)
        except Exception:
            self.destroy(record)
            raise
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
        tag_set = self._storage.get_bucket_tagging(Bucket=bucket).get("TagSet", [])
        if {"Key": TAG_KEY, "Value": TAG_VALUE} not in tag_set:
            return
        self._storage.delete_bucket(Bucket=bucket)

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

        def attempt(description: str, action) -> None:
            try:
                action()
            except Exception as error:
                if not needs_no_further_deleting(error):
                    failures.append(f"{description}: {error}")

        if record.runtime_id:
            attempt(
                "delete runtime",
                lambda: self._control.delete_agent_runtime(agentRuntimeId=record.runtime_id),
            )
        if record.memory_id:
            attempt("delete memory", lambda: self._control.delete_memory(memoryId=record.memory_id))
        if record.bucket and record.code_key:
            attempt(
                "delete code",
                lambda: self._storage.delete_object(Bucket=record.bucket, Key=record.code_key),
            )
        if record.bucket:
            attempt(
                "delete empty bucket", lambda: self._delete_bucket_if_ours_and_empty(record.bucket)
            )
        if failures:
            raise DeploymentError("; ".join(failures))
