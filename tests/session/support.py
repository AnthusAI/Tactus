import threading
from decimal import Decimal
from typing import Any, Dict


class FakeClientError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeSessionTable:
    """Implements the slice of the boto3 Table API that sessions use, with its sharp edges."""

    def __init__(self):
        self.items: Dict[tuple, Dict[str, Any]] = {}
        self._lock = threading.RLock()

    @staticmethod
    def _reject_floats(values: Dict[str, Any]) -> None:
        for value in values.values():
            if isinstance(value, float):
                raise TypeError("Float types are not supported. Use Decimal types instead.")

    def put_item(self, Item, ConditionExpression=None, ExpressionAttributeValues=None, **ignored):
        self._reject_floats(Item)
        if ExpressionAttributeValues:
            self._reject_floats(ExpressionAttributeValues)
        with self._lock:
            key = (Item["inbox_id"], Item["record_key"])
            if ConditionExpression is not None:
                stored = self.items.get(key)
                lease_is_live = stored is not None and stored["lease_deadline"] >= Decimal(
                    ExpressionAttributeValues[":now"]
                )
                if lease_is_live:
                    raise FakeClientError("ConditionalCheckFailedException")
            self.items[key] = {
                name: (
                    Decimal(value)
                    if isinstance(value, int) and not isinstance(value, bool)
                    else value
                )
                for name, value in Item.items()
            }

    def get_item(self, Key, ConsistentRead=False):
        with self._lock:
            stored = self.items.get((Key["inbox_id"], Key["record_key"]))
            return {"Item": dict(stored)} if stored is not None else {}

    def delete_item(self, Key, ConditionExpression=None, ExpressionAttributeValues=None, **ignored):
        with self._lock:
            key = (Key["inbox_id"], Key["record_key"])
            stored = self.items.get(key)
            if ConditionExpression is not None and (
                stored is None or stored["holder_id"] != ExpressionAttributeValues[":holder"]
            ):
                raise FakeClientError("ConditionalCheckFailedException")
            self.items.pop(key, None)
