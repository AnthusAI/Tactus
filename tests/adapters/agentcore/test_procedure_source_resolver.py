"""An AgentCore runtime whose host loads procedures as data, one source per invocation."""

from datetime import datetime, timedelta, timezone

import pytest

from tactus.adapters.agentcore.invocation_handler import (
    InvocationHandlerConfigurationError,
    create_invocation_handler,
)
from tactus.session import ProcedureSource

COUNTING_PROCEDURE_TEMPLATE = """
Procedure {
    input = { resume_at = field.string{default = ""} },
    function(input)
        State.increment("runs")
        if input.resume_at ~= "" then
            Procedure.defer({key = "cooling-off", resume_at = input.resume_at, reason = "wait"})
        end
        return { runs = State.get("runs"), written_by = "%s" }
    end
}
"""

REACTIVE_PROCEDURE = """
Procedure { mode = "reactive" }
Inbox { sources = {"orders"} }
On.event "any order" { source = "orders", handle = function(event) end }
"""

FIRST_VERSION = ProcedureSource("newsroom.counting", "v1", COUNTING_PROCEDURE_TEMPLATE % "one")
SECOND_VERSION = ProcedureSource("newsroom.counting", "v2", COUNTING_PROCEDURE_TEMPLATE % "two")
FAR_FUTURE = "2999-01-01T00:00:00Z"


class PublishedProcedures:
    """Stands in for the host's own store: the version named in the payload, or the newest."""

    def __init__(self):
        self.versions = {"v1": FIRST_VERSION, "v2": SECOND_VERSION}
        self.published_label = "v1"
        self.calls = []

    def __call__(self, payload, runtime_session_id):
        self.calls.append((payload.get("procedure_version"), runtime_session_id))
        return self.versions[payload.get("procedure_version") or self.published_label]


def short_run_handler(published):
    return create_invocation_handler(
        procedure_source_resolver=published,
        runtime_options={"short_run_session": True},
    )


def test_the_handler_runs_the_source_the_host_resolves_for_the_invocation():
    published = PublishedProcedures()
    handler = create_invocation_handler(procedure_source_resolver=published)
    outcome = handler({"input": {}}, "session-resolved")
    assert outcome == {"status": "COMPLETED", "result": {"runs": 1, "written_by": "one"}}
    assert published.calls == [(None, "session-resolved")]


def test_one_session_runs_successive_versions_and_keeps_its_state():
    published = PublishedProcedures()
    handler = short_run_handler(published)
    assert handler({"input": {}}, "session-versions")["result"]["runs"] == 1
    published.published_label = "v2"
    second = handler({"input": {}}, "session-versions")
    assert second["result"] == {"runs": 2, "written_by": "two"}


def test_a_waiting_run_refuses_another_version_and_names_both():
    published = PublishedProcedures()
    handler = short_run_handler(published)
    waiting = handler({"input": {"resume_at": FAR_FUTURE}}, "session-paused")
    assert waiting["status"] == "WAITING_FOR_TIME"
    published.published_label = "v2"
    refused = handler({}, "session-paused")
    assert refused["status"] == "FAILED"
    assert "version v1" in refused["error"] and "version v2" in refused["error"]
    still_waiting = handler({"procedure_version": "v1"}, "session-paused")
    assert still_waiting["status"] == "WAITING_FOR_TIME"


def test_a_waiting_run_resumes_on_another_version_when_the_payload_accepts_it():
    published = PublishedProcedures()
    handler = short_run_handler(published)
    soon = (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
    assert handler({"input": {"resume_at": soon}}, "session-accept")["status"] == "WAITING_FOR_TIME"
    published.published_label = "v2"
    import time

    time.sleep(1.2)
    resumed = handler({"accept_changed_procedure_version": True}, "session-accept")
    assert resumed["status"] == "COMPLETED", resumed
    assert resumed["result"]["written_by"] == "two"


def test_a_reactive_procedure_from_the_resolver_is_refused_by_name_and_version():
    handler = create_invocation_handler(
        procedure_source_resolver=lambda payload, session: ProcedureSource(
            "newsroom.listener", "v7", REACTIVE_PROCEDURE
        )
    )
    refused = handler({"input": {}}, "session-reactive")
    assert refused["status"] == "FAILED"
    assert "newsroom.listener version v7" in refused["error"]


def test_the_handler_takes_a_path_or_a_resolver_but_not_both_or_neither(tmp_path):
    with pytest.raises(InvocationHandlerConfigurationError):
        create_invocation_handler()
    procedure_path = tmp_path / "counting.tac"
    procedure_path.write_text(FIRST_VERSION.source_text)
    with pytest.raises(InvocationHandlerConfigurationError):
        create_invocation_handler(procedure_path, procedure_source_resolver=PublishedProcedures())


def test_the_runtime_app_is_built_around_a_resolver_without_a_packaged_file():
    from tactus.adapters.agentcore.runtime_app import build_runtime_app

    app = build_runtime_app(None, procedure_source_resolver=PublishedProcedures())
    assert app is not None
