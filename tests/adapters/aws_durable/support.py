import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from aws_durable_execution_sdk_python.config import Duration
from aws_durable_execution_sdk_python_testing.runner import DurableFunctionTestRunner

from tactus.adapters.aws_durable import (
    CheckpointRequest,
    build_default_operation_registry,
    create_durable_handler,
)
from tactus.adapters.aws_durable.operations import run_as_durable_step
from tactus.protocols.models import HITLResponse
from tactus.core.mocking import MockManager


def registry_with_waiting_approval():
    registry = build_default_operation_registry()

    def approve_after_durable_wait(execution_context: Any, request: CheckpointRequest) -> Any:
        execution_context.durable_context.wait(Duration.from_seconds(1), name=request.step_name)
        return HITLResponse(value=True, responded_at=datetime.now(timezone.utc), timed_out=False)

    registry.register_prefix("hitl_", approve_after_durable_wait)
    return registry


def registry_with_waiting_approval_and_inline_scheduled_continuation():
    registry = registry_with_waiting_approval()
    registry.register_exact("scheduled_continuation", run_as_durable_step)
    return registry


class InvocationRecorder:
    def __init__(self):
        self.runtime_configurations = 0
        self.probe_events: List[str] = []

    def probe_module(self):
        return {"record": lambda event: self.probe_events.append(str(event))}


def mock_agent_turns(
    agent_to_messages: Dict[str, List[str]], recorder: Optional[InvocationRecorder] = None
):
    def configure(runtime, scope):
        if recorder is not None:
            recorder.runtime_configurations += 1
            runtime.python_modules["probe"] = recorder.probe_module()
        runtime.mock_manager = MockManager()
        runtime.external_agent_mocks = {
            agent_name: [{"message": message} for message in messages]
            for agent_name, messages in agent_to_messages.items()
        }

    return configure


def run_to_completion(handler, input_payload: Dict[str, Any] = None):
    with DurableFunctionTestRunner(handler=handler) as runner:
        return runner.run(input=json.dumps(input_payload or {}), execution_timeout=60)


def build_handler(source_or_path, **options):
    return create_durable_handler(source_or_path, **options)


def step_names(result) -> List[str]:
    return [operation.name for operation in result.operations]
