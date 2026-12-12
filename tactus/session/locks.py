"""Locks that let a session handle one event at a time, however many events arrive together."""

import contextlib
import fcntl
import re
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from tactus.adapters.storage_identifiers import validate_storage_identifier
from tactus.adapters.tenant_scope import resolve_tenant_scope, scoped_partition_prefix

CONDITIONAL_CHECK_FAILED_CODE = "ConditionalCheckFailedException"
SESSION_LOCK_PARTITION_KEY_ATTRIBUTE_NAME = "inbox_id"
SESSION_LOCK_SORT_KEY_ATTRIBUTE_NAME = "record_key"


class SessionLockTimeout(RuntimeError):
    """The session stayed locked by another run for longer than the caller was willing to wait."""


def safe_file_name_for(session_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", session_id)


class FileSessionLock:
    """One lock file per session on a local disk, released by the operating system if a run dies."""

    def __init__(self, directory: Path):
        self._directory = Path(directory)
        self._directory.mkdir(parents=True, exist_ok=True)

    @contextlib.contextmanager
    def hold(self, session_id: str) -> Iterator[None]:
        lock_path = self._directory / f"{safe_file_name_for(session_id)}.lock"
        with open(lock_path, "a") as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file, fcntl.LOCK_UN)


def is_conditional_check_failure(error: Exception) -> bool:
    error_response = getattr(error, "response", None)
    if not isinstance(error_response, dict):
        return False
    return error_response.get("Error", {}).get("Code") == CONDITIONAL_CHECK_FAILED_CODE


class DynamoDbSessionLock:
    """A lease in a DynamoDB table, for hosts without a queue that serializes events.

    A holder writes its lease with a conditional put and a deadline. A lease whose deadline
    passed belongs to a run that died, so the next caller takes it over. Use a lease longer
    than the longest run.
    """

    def __init__(
        self,
        table: Any,
        lease_seconds: float = 900,
        maximum_wait_seconds: float = 60,
        poll_seconds: float = 0.5,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        tenant_scope: Optional[str] = None,
    ):
        self._table = table
        self._tenant_scope = resolve_tenant_scope(tenant_scope, "DynamoDbSessionLock")
        self._partition_prefix = scoped_partition_prefix(self._tenant_scope, "session-lock")
        self._lease_seconds = lease_seconds
        self._maximum_wait_seconds = maximum_wait_seconds
        self._poll_seconds = poll_seconds
        self._clock = clock
        self._sleep = sleep

    def _key(self, session_id: str) -> dict:
        if self._tenant_scope is not None:
            validate_storage_identifier(session_id, "session id")
        return {
            SESSION_LOCK_PARTITION_KEY_ATTRIBUTE_NAME: f"{self._partition_prefix}{session_id}",
            SESSION_LOCK_SORT_KEY_ATTRIBUTE_NAME: "lease",
        }

    def _try_acquire(self, session_id: str, holder_id: str) -> bool:
        now = self._clock()
        item = dict(self._key(session_id))
        item["holder_id"] = holder_id
        item["lease_deadline"] = int(now + self._lease_seconds)
        try:
            self._table.put_item(
                Item=item,
                ConditionExpression="attribute_not_exists(holder_id) OR lease_deadline < :now",
                ExpressionAttributeValues={":now": int(now)},
            )
            return True
        except Exception as error:
            if is_conditional_check_failure(error):
                return False
            raise

    @contextlib.contextmanager
    def hold(self, session_id: str, holder_id: Optional[str] = None) -> Iterator[None]:
        holder_id = holder_id or str(uuid.uuid4())
        give_up_at = self._clock() + self._maximum_wait_seconds
        while not self._try_acquire(session_id, holder_id):
            if self._clock() >= give_up_at:
                raise SessionLockTimeout(
                    f"Session {session_id!r} stayed locked for {self._maximum_wait_seconds} seconds."
                )
            self._sleep(self._poll_seconds)
        try:
            yield
        finally:
            with contextlib.suppress(Exception):
                self._table.delete_item(
                    Key=self._key(session_id),
                    ConditionExpression="holder_id = :holder",
                    ExpressionAttributeValues={":holder": holder_id},
                )
