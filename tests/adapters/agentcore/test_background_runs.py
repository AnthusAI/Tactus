"""A run started in the background keeps the runtime busy and leaves its outcome behind."""

import threading
import time

from bedrock_agentcore.runtime import BedrockAgentCoreApp
from starlette.testclient import TestClient

from tactus.adapters.agentcore.runtime_app import BackgroundRuns, build_runtime_app
from tactus.session import ProcedureSource

SESSION_HEADER = "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id"
SESSION_ID = "session-background-0123456789-0123456789"

COUNTING_PROCEDURE = """
Procedure {
    function(input)
        State.increment("runs")
        return { runs = State.get("runs") }
    end
}
"""


class HandlerThatWorksUntilReleased:
    def __init__(self, outcome=None, error=None):
        self.release = threading.Event()
        self.started = threading.Event()
        self.invocations = []
        self._outcome = outcome or {"status": "COMPLETED", "result": {"done": True}}
        self._error = error

    def invoke(self, payload, runtime_session_id):
        self.invocations.append((payload, runtime_session_id))
        self.started.set()
        assert self.release.wait(timeout=10)
        if self._error is not None:
            raise self._error
        return self._outcome

    async def invoke_async(self, payload, runtime_session_id):
        return self.invoke(payload, runtime_session_id)

    def recorded_status(self, runtime_session_id):
        return {"status": "COMPLETED", "saved_steps": 0}


def app_around(handler, outcomes):
    app = BedrockAgentCoreApp()
    background_runs = BackgroundRuns(
        app, handler, lambda session_id, outcome: outcomes.append((session_id, outcome))
    )

    @app.entrypoint
    async def entrypoint(payload, context):
        if payload.get("status_query"):
            if background_runs.is_running(context.session_id):
                return {"status": "RUNNING"}
            return handler.recorded_status(context.session_id)
        return background_runs.accept(payload, context.session_id, task_name="run")

    return app


def post(client, payload, session_id=SESSION_ID):
    return client.post("/invocations", json=payload, headers={SESSION_HEADER: session_id}).json()


def wait_until(condition, seconds=10.0):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


def test_a_background_run_is_accepted_at_once_and_the_app_is_busy_while_it_works():
    handler, outcomes = HandlerThatWorksUntilReleased(), []
    with TestClient(app_around(handler, outcomes)) as client:
        assert client.get("/ping").json()["status"] == "Healthy"
        assert post(client, {"background": True, "input": {}}) == {"status": "ACCEPTED"}
        assert handler.started.wait(timeout=10)
        assert client.get("/ping").json()["status"] == "HealthyBusy"
        assert post(client, {"status_query": True}) == {"status": "RUNNING"}
        handler.release.set()
        assert wait_until(lambda: client.get("/ping").json()["status"] == "Healthy")
        assert outcomes == [(SESSION_ID, {"status": "COMPLETED", "result": {"done": True}})]
        assert post(client, {"status_query": True})["status"] == "COMPLETED"


def test_a_second_invocation_of_a_session_that_is_working_starts_nothing():
    handler, outcomes = HandlerThatWorksUntilReleased(), []
    with TestClient(app_around(handler, outcomes)) as client:
        post(client, {"background": True, "input": {}})
        assert handler.started.wait(timeout=10)
        assert post(client, {"background": True, "input": {}}) == {"status": "RUNNING"}
        handler.release.set()
        assert wait_until(lambda: len(outcomes) == 1)
        assert len(handler.invocations) == 1


def test_a_background_run_that_raises_frees_the_app_and_reports_the_failure():
    handler, outcomes = HandlerThatWorksUntilReleased(error=RuntimeError("the model is down")), []
    with TestClient(app_around(handler, outcomes)) as client:
        post(client, {"background": True, "input": {}})
        handler.release.set()
        assert wait_until(lambda: len(outcomes) == 1)
        assert outcomes[0][1] == {"status": "FAILED", "error": "the model is down"}
        assert wait_until(lambda: client.get("/ping").json()["status"] == "Healthy")


def test_a_listener_that_fails_does_not_keep_the_app_busy():
    handler = HandlerThatWorksUntilReleased()
    app = BedrockAgentCoreApp()

    def failing_listener(session_id, outcome):
        raise RuntimeError("the queue is gone")

    background_runs = BackgroundRuns(app, handler, failing_listener)

    @app.entrypoint
    async def entrypoint(payload, context):
        return background_runs.accept(payload, context.session_id, task_name="run")

    with TestClient(app) as client:
        post(client, {"background": True})
        handler.release.set()
        assert wait_until(lambda: client.get("/ping").json()["status"] == "Healthy")
        assert not background_runs.is_running(SESSION_ID)


def test_the_packaged_app_runs_a_procedure_in_the_background_and_records_its_outcome():
    outcomes = []
    app = build_runtime_app(
        None,
        procedure_source_resolver=lambda payload, session_id: ProcedureSource(
            "newsroom.counting", "v1", COUNTING_PROCEDURE
        ),
        background_outcome_listener=lambda session_id, outcome: outcomes.append(
            (session_id, outcome)
        ),
    )
    with TestClient(app) as client:
        assert post(client, {"background": True, "input": {}}) == {"status": "ACCEPTED"}
        assert wait_until(lambda: len(outcomes) == 1)
        assert outcomes == [(SESSION_ID, {"status": "COMPLETED", "result": {"runs": 1}})]
        assert wait_until(lambda: post(client, {"status_query": True})["status"] == "COMPLETED")
        assert client.get("/ping").json()["status"] == "Healthy"


def test_an_ordinary_invocation_still_answers_with_the_outcome():
    app = build_runtime_app(
        None,
        procedure_source_resolver=lambda payload, session_id: ProcedureSource(
            "newsroom.counting", "v1", COUNTING_PROCEDURE
        ),
    )
    with TestClient(app) as client:
        assert post(client, {"input": {}}) == {"status": "COMPLETED", "result": {"runs": 1}}
