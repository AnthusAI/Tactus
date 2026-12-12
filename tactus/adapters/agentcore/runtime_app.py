"""Ready-made AgentCore Runtime application for a packaged Tactus procedure.

Set TACTUS_PROCEDURE_PATH to the procedure file packaged with the runtime. Set
TACTUS_AGENTCORE_MEMORY_ID to keep checkpoints and policy history in an AgentCore Memory
resource. Set TACTUS_AGENTCORE_RUNTIME_ARN to let the procedure start children (await_children)
and, with TACTUS_AGENTCORE_SCHEDULER_ROLE_ARN, to schedule timers and request timeouts.
Set TACTUS_SHORT_RUN_SESSION=true to treat each invocation of a runtime session as one short run of
a reactive agent: the session keeps State, conversation history and policy history, and every
invocation starts with fresh checkpoints (see docs/REACTIVE_AGENTS.md). In that mode the runtime also
fills the procedure input named by TACTUS_CLOCK_INPUT_NAME (default now_epoch) with the current time
in seconds when the invocation does not carry one; set it to an empty string to turn that off. The HTTP contract is the runtime's own: POST /invocations and GET /ping.

Set TACTUS_TENANT_SCOPE to a fixed tenant for this runtime, or TACTUS_TENANT_SCOPE_SESSION_DELIMITER
to take the tenant from the part of the runtime session id before that delimiter (use this only
when the operator's front door builds session ids from the authenticated tenant). Set
TACTUS_REQUIRE_TENANT_SCOPE=1 to refuse to start without a scope source.

Set TACTUS_OPERATOR_POLICY_PATH to a Dogwood policy file in the package (`package
--operator-policy` does this) to give every run an operator policy.

Run it as the runtime entry point with: python -m tactus.adapters.agentcore.runtime_app

A run that may work for longer than one request allows (15 minutes) is started in the
background: send "background": true in the payload. The invocation answers
{"status": "ACCEPTED"} at once, the run goes on in a worker thread, and the app reports itself
busy on GET /ping for as long as it runs, so the service keeps the session alive (up to the
service's session lifetime). The run's outcome is stored with its checkpoints; read it by
invoking the same session with "status_query": true, or have build_runtime_app call your
background_outcome_listener with it.

A host application that stores procedures as data builds the app itself: it calls
build_runtime_app(None, procedure_source_resolver=...) with a function that returns the
ProcedureSource for each invocation, and packages its own entry point around the result
(`tactus agentcore package --entry-point`). See docs/AGENTCORE.md.
"""

import asyncio
import logging
import os
from pathlib import Path
from collections.abc import MutableMapping
from typing import Any, Callable, Dict, Mapping, Optional

from bedrock_agentcore.runtime import BedrockAgentCoreApp

from tactus.adapters.agentcore.invocation_handler import (
    ProcedureInvocationHandler,
    ProcedureSourceResolver,
    create_invocation_handler,
)
from tactus.adapters.agentcore.child_waits import (
    AgentCoreRuntimeChildStarter,
    ParentNotifier,
)
from tactus.adapters.agentcore.resume_scheduler import EventBridgeResumeScheduler
from tactus.adapters.tenant_scope import (
    TENANT_SCOPE_ENVIRONMENT_VARIABLE,
    tenant_scope_is_required,
)

PROCEDURE_PATH_ENVIRONMENT_VARIABLE = "TACTUS_PROCEDURE_PATH"
MEMORY_ID_ENVIRONMENT_VARIABLE = "TACTUS_AGENTCORE_MEMORY_ID"
REGION_ENVIRONMENT_VARIABLE = "AWS_REGION"
RUNTIME_ARN_ENVIRONMENT_VARIABLE = "TACTUS_AGENTCORE_RUNTIME_ARN"
SCHEDULER_ROLE_ARN_ENVIRONMENT_VARIABLE = "TACTUS_AGENTCORE_SCHEDULER_ROLE_ARN"
SHORT_RUN_SESSION_ENVIRONMENT_VARIABLE = "TACTUS_SHORT_RUN_SESSION"
SAVED_HISTORY_LIMIT_ENVIRONMENT_VARIABLE = "TACTUS_SAVED_HISTORY_MESSAGE_LIMIT"
CLOCK_INPUT_ENVIRONMENT_VARIABLE = "TACTUS_CLOCK_INPUT_NAME"
DEFAULT_CLOCK_INPUT_NAME = "now_epoch"
TENANT_SCOPE_SESSION_DELIMITER_ENVIRONMENT_VARIABLE = "TACTUS_TENANT_SCOPE_SESSION_DELIMITER"

BACKGROUND_KEY = "background"
STATUS_QUERY_KEY = "status_query"
STATUS_ACCEPTED = "ACCEPTED"
STATUS_RUNNING = "RUNNING"
STATUS_FAILED = "FAILED"

BackgroundOutcomeListener = Callable[[str, Dict[str, Any]], None]

logger = logging.getLogger(__name__)


class RuntimeAppConfigurationError(RuntimeError):
    pass


class BackgroundRuns:
    """Runs invocations in worker threads while the app reports itself busy.

    The runtime's event loop stays free to answer the invocation and the service's pings while
    a run's blocking work goes on. Every run is registered with the app as an async task, which
    is what makes GET /ping answer HealthyBusy, and that is what keeps a session alive past the
    limit of one request.
    """

    def __init__(
        self,
        app: BedrockAgentCoreApp,
        invocation_handler: ProcedureInvocationHandler,
        outcome_listener: Optional[BackgroundOutcomeListener] = None,
    ):
        self._app = app
        self._invocation_handler = invocation_handler
        self._outcome_listener = outcome_listener
        self._sessions_running: set = set()

    def is_running(self, runtime_session_id: str) -> bool:
        return runtime_session_id in self._sessions_running

    def accept(self, payload: dict, runtime_session_id: str, task_name: str) -> dict:
        if self.is_running(runtime_session_id):
            return {"status": STATUS_RUNNING}
        task_identifier = self._app.add_async_task(f"{task_name}-{runtime_session_id}")
        self._sessions_running.add(runtime_session_id)

        def run_to_completion() -> None:
            try:
                outcome = self._invocation_handler.invoke(payload, runtime_session_id)
            except Exception as run_error:
                logger.exception("background run failed")
                outcome = {"status": STATUS_FAILED, "error": str(run_error)}
            finally:
                self._sessions_running.discard(runtime_session_id)
                self._app.complete_async_task(task_identifier)
            self._tell_listener(runtime_session_id, outcome)

        asyncio.get_running_loop().run_in_executor(None, run_to_completion)
        return {"status": STATUS_ACCEPTED}

    def _tell_listener(self, runtime_session_id: str, outcome: Dict[str, Any]) -> None:
        if self._outcome_listener is None:
            return
        try:
            self._outcome_listener(runtime_session_id, outcome)
        except Exception:
            logger.exception("the background outcome listener failed")


def build_runtime_app(
    procedure_path: Optional[Path],
    *,
    procedure_source_resolver: Optional[ProcedureSourceResolver] = None,
    memory_id: Optional[str] = None,
    region_name: Optional[str] = None,
    runtime_arn: Optional[str] = None,
    scheduler_role_arn: Optional[str] = None,
    short_run_session: bool = False,
    saved_history_message_limit: int = 100,
    environment: Optional[Mapping[str, str]] = None,
    clock_input_name: Optional[str] = None,
    background_outcome_listener: Optional[BackgroundOutcomeListener] = None,
    tenant_scope: Optional[str] = None,
    tenant_scope_session_delimiter: Optional[str] = None,
    require_tenant_scope: bool = False,
) -> BedrockAgentCoreApp:
    if (
        memory_id
        and require_tenant_scope
        and not tenant_scope
        and not tenant_scope_session_delimiter
    ):
        raise RuntimeAppConfigurationError(
            f"A tenant scope is required: set {TENANT_SCOPE_ENVIRONMENT_VARIABLE} or "
            f"{TENANT_SCOPE_SESSION_DELIMITER_ENVIRONMENT_VARIABLE}."
        )
    handler_options: dict = {
        "memory_id": memory_id,
        "region_name": region_name,
        "tenant_scope": tenant_scope,
        "tenant_scope_session_delimiter": tenant_scope_session_delimiter,
        "require_tenant_scope": require_tenant_scope,
    }
    if short_run_session:
        handler_options["runtime_options"] = {
            "short_run_session": True,
            "saved_history_message_limit": saved_history_message_limit,
        }
        handler_options["clock_input_name"] = clock_input_name
    if runtime_arn:
        handler_options["child_starter"] = AgentCoreRuntimeChildStarter(
            runtime_arn, region_name=region_name
        )
        handler_options["parent_notifier"] = ParentNotifier(region_name=region_name)
        if scheduler_role_arn:
            handler_options["resume_scheduler"] = EventBridgeResumeScheduler(
                runtime_arn, scheduler_role_arn, region_name=region_name
            )
    from tactus.policy.operator_policy_sources import with_hosted_operator_policy

    handler_options["runtime_options"] = with_hosted_operator_policy(
        handler_options.get("runtime_options"),
        os.environ if environment is None else environment,
        base_directory=(
            procedure_path.resolve().parent.parent if procedure_path is not None else Path.cwd()
        ),
    )
    if procedure_source_resolver is not None:
        handler_options["procedure_source_resolver"] = procedure_source_resolver
    invocation_handler = create_invocation_handler(procedure_path, **handler_options)
    app = BedrockAgentCoreApp()
    background_runs = BackgroundRuns(app, invocation_handler, background_outcome_listener)

    @app.entrypoint
    async def entrypoint(payload: Any, context: Any) -> Any:
        payload = payload or {}
        if payload.get(STATUS_QUERY_KEY):
            if background_runs.is_running(context.session_id):
                return {"status": STATUS_RUNNING}
            return await asyncio.to_thread(invocation_handler.recorded_status, context.session_id)
        if payload.get("parent") and not payload.get("resume"):
            return background_runs.accept(payload, context.session_id, task_name="child")
        if payload.get(BACKGROUND_KEY):
            return background_runs.accept(payload, context.session_id, task_name="run")
        return await invocation_handler.invoke_async(payload, context.session_id)

    return app


def build_runtime_app_from_environment(environment: Optional[Mapping[str, str]] = None):
    environment = os.environ if environment is None else environment
    from tactus.policy.host_logging import send_policy_decisions_to_the_host_log

    send_policy_decisions_to_the_host_log()
    if isinstance(environment, MutableMapping):
        from tactus.adapters.model_key_secret import load_model_key_from_secret_when_configured

        # TACTUS_MODEL_KEY_SECRET_ID keeps the key out of the runtime's configuration.
        load_model_key_from_secret_when_configured(environment)
    configured_path = environment.get(PROCEDURE_PATH_ENVIRONMENT_VARIABLE)
    if not configured_path:
        raise RuntimeAppConfigurationError(
            f"Set {PROCEDURE_PATH_ENVIRONMENT_VARIABLE} to the procedure file packaged "
            "with this runtime."
        )
    procedure_path = Path(configured_path)
    if not procedure_path.is_file():
        raise RuntimeAppConfigurationError(f"{procedure_path} is not a file.")
    return build_runtime_app(
        procedure_path,
        memory_id=environment.get(MEMORY_ID_ENVIRONMENT_VARIABLE),
        region_name=environment.get(REGION_ENVIRONMENT_VARIABLE),
        runtime_arn=environment.get(RUNTIME_ARN_ENVIRONMENT_VARIABLE),
        scheduler_role_arn=environment.get(SCHEDULER_ROLE_ARN_ENVIRONMENT_VARIABLE),
        short_run_session=environment.get(SHORT_RUN_SESSION_ENVIRONMENT_VARIABLE, "").lower()
        in ("1", "true", "yes"),
        saved_history_message_limit=int(
            environment.get(SAVED_HISTORY_LIMIT_ENVIRONMENT_VARIABLE, "100")
        ),
        environment=environment,
        clock_input_name=environment.get(CLOCK_INPUT_ENVIRONMENT_VARIABLE, DEFAULT_CLOCK_INPUT_NAME)
        or None,
        tenant_scope=environment.get(TENANT_SCOPE_ENVIRONMENT_VARIABLE) or None,
        tenant_scope_session_delimiter=environment.get(
            TENANT_SCOPE_SESSION_DELIMITER_ENVIRONMENT_VARIABLE
        )
        or None,
        require_tenant_scope=tenant_scope_is_required(environment=environment),
    )


if __name__ == "__main__":
    build_runtime_app_from_environment().run()
