import itertools
from typing import Any, Dict, List

from tactus.adapters.agentcore.memory_storage import AGENTCORE_JSON_PAYLOAD_LIMIT_BYTES
import json


class FakeAgentCoreMemoryClient:
    """Behaves like the bedrock-agentcore data plane for events, as observed on real AWS."""

    def __init__(self, page_size_limit: int = 10, fail_on_create_number: int = 0):
        self.stored_events: List[Dict[str, Any]] = []
        self.total_payload_bytes_written = 0
        self.create_call_count = 0
        self.list_call_count = 0
        self.fail_on_create_number = fail_on_create_number
        self.page_size_limit = page_size_limit
        self._event_counter = itertools.count(1)

    def create_event(self, **request: Any) -> Dict[str, Any]:
        self.create_call_count += 1
        if self.create_call_count == self.fail_on_create_number:
            raise ConnectionError("the write was lost")
        for payload_item in request["payload"]:
            if "json" in payload_item:
                size = len(json.dumps(payload_item["json"]).encode("utf-8"))
                if size > AGENTCORE_JSON_PAYLOAD_LIMIT_BYTES:
                    raise ValueError("JSON payload size exceeds the maximum allowed size")
                self.total_payload_bytes_written += size
        event = {
            "eventId": f"event-{next(self._event_counter)}",
            "memoryId": request["memoryId"],
            "actorId": request["actorId"],
            "sessionId": request["sessionId"],
            "eventTimestamp": request["eventTimestamp"],
            "payload": request["payload"],
            "metadata": request.get("metadata", {}),
        }
        self.stored_events.append(event)
        return {"event": event}

    def events_of_record_type(self, record_type: str) -> List[Dict[str, Any]]:
        return [
            event
            for event in self.stored_events
            if event["metadata"].get("record_type", {}).get("stringValue") == record_type
        ]

    def list_events(self, **request: Any) -> Dict[str, Any]:
        self.list_call_count += 1
        matching = [
            event
            for event in self.stored_events
            if event["sessionId"] == request["sessionId"]
            and event["actorId"] == request["actorId"]
            and self._matches_metadata_filter(event, request.get("filter"))
        ]
        matching.sort(key=lambda event: event["eventTimestamp"], reverse=True)
        start = int(request.get("nextToken") or 0)
        page_size = min(request.get("maxResults", 100), self.page_size_limit)
        page = matching[start : start + page_size]
        response: Dict[str, Any] = {"events": page}
        if start + page_size < len(matching):
            response["nextToken"] = str(start + page_size)
        return response

    @staticmethod
    def _matches_metadata_filter(event: Dict[str, Any], event_filter: Any) -> bool:
        if not event_filter:
            return True
        for condition in event_filter.get("eventMetadata", []):
            key = condition["left"]["metadataKey"]
            expected = condition["right"]["metadataValue"]["stringValue"]
            if event["metadata"].get(key, {}).get("stringValue") != expected:
                return False
        return True
