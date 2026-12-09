import json
import queue
import time
from typing import Any, Dict, List, Optional

from aws_durable_execution_sdk_python_testing.runner import DurableFunctionTestRunner

from tactus.adapters.aws_durable import (
    ApprovalDispatcher,
    build_default_operation_registry,
    create_durable_handler,
)
from tactus.core.mocking import MockManager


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


SUSPENSION_SETTLE_SECONDS = 0.75


class ApprovalAnswerer:
    """Collects approval notices and answers each one the way an approval endpoint would."""

    def __init__(self, answer_for_notice=None):
        self.answer_for_notice = answer_for_notice
        self.notices: List[Any] = []
        self.pending_notices: "queue.Queue" = queue.Queue()
        self.dispatcher = ApprovalDispatcher([self._record_notice])

    def _record_notice(self, notice):
        self.notices.append(notice)
        self.pending_notices.put(notice)

    def registry(self):
        return build_default_operation_registry(approval_dispatcher=self.dispatcher)


def run_answering_approvals(
    handler,
    answerer: ApprovalAnswerer,
    input_payload: Optional[Dict[str, Any]] = None,
    registered_functions: Optional[Dict[str, Any]] = None,
    execution_timeout: int = 60,
):
    with DurableFunctionTestRunner(handler=handler) as runner:
        for function_name, function_handler in (registered_functions or {}).items():
            runner.register_durable_function(function_name, function_handler)
        execution_arn = runner.run_async(
            input=json.dumps(input_payload or {}), execution_timeout=execution_timeout
        )
        while answerer.answer_for_notice is not None:
            try:
                notice = answerer.pending_notices.get(timeout=3)
            except queue.Empty:
                break
            answer = answerer.answer_for_notice(notice)
            time.sleep(SUSPENSION_SETTLE_SECONDS)
            if answer is None:
                continue
            runner.send_callback_success(notice.callback_id, json.dumps(answer).encode("utf-8"))
        return runner.wait_for_result(execution_arn, timeout=execution_timeout)


def python_modules_configurator(python_modules: Dict[str, Dict[str, Any]]):
    def configure(runtime, scope):
        runtime.python_modules.update(python_modules)

    return configure
