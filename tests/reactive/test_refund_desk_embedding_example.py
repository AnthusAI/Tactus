import importlib.util
import json
import signal
import subprocess
import sys
import time
from types import SimpleNamespace
import urllib.error
import urllib.request
from pathlib import Path

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_PROCEDURE_PATH = REPOSITORY_ROOT / "examples" / "86-reactive-refund-desk.tac"
SERVICE_SCRIPT_PATH = REPOSITORY_ROOT / "examples" / "embedding" / "refund_desk_webhook_service.py"

service_module_specification = importlib.util.spec_from_file_location(
    "refund_desk_webhook_service", SERVICE_SCRIPT_PATH
)
service_module = importlib.util.module_from_spec(service_module_specification)
sys.modules["refund_desk_webhook_service"] = service_module
service_module_specification.loader.exec_module(service_module)


def post_event(service, event_payload, path="/events"):
    request = urllib.request.Request(
        f"http://127.0.0.1:{service.port}{path}",
        data=json.dumps(event_payload).encode("utf-8"),
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as http_error:
        return http_error.code, json.loads(http_error.read())


def refund_event(identifier, sender="ada@example.org", subject="Refund please"):
    return {"source": "email", "id": identifier, "subject": subject, "from": sender}


def wait_for(condition, timeout_seconds=15.0):
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def refund_desk_service():
    dispatched_messages = []
    service = service_module.RefundDeskWebhookService(
        on_outbound_message=dispatched_messages.append
    ).start()
    service.dispatched_messages = dispatched_messages
    yield service
    service.stop()


def test_webhook_post_matches_rule_and_dispatches_a_paced_outbound_message(refund_desk_service):
    status_code, response_body = post_event(refund_desk_service, refund_event("w-1"))
    assert status_code == 202
    assert response_body == {"forwarded": True, "accepted": True}
    assert wait_for(lambda: len(refund_desk_service.dispatched_messages) == 1)
    first_message = refund_desk_service.dispatched_messages[0]
    assert first_message["id"] == "refund-reply-w-1"
    assert first_message["to"] == "ada@example.org"

    post_event(refund_desk_service, refund_event("w-2", sender="bo@example.org"))
    refund_desk_service.running_procedure.wait_until_idle()
    assert len(refund_desk_service.dispatched_messages) == 1
    assert refund_desk_service.running_procedure.queued_outbound_count() == 1


def test_duplicate_webhook_delivery_is_not_accepted_twice(refund_desk_service):
    post_event(refund_desk_service, refund_event("w-1"))
    status_code, response_body = post_event(refund_desk_service, refund_event("w-1"))
    assert status_code == 202
    assert response_body["accepted"] is False


def test_invalid_webhook_payloads_are_rejected_without_reaching_the_procedure(
    refund_desk_service,
):
    assert post_event(refund_desk_service, {"source": "unknown"})[0] == 422
    assert post_event(refund_desk_service, ["not", "an", "event"])[0] == 400
    assert post_event(refund_desk_service, refund_event("w-1"), path="/elsewhere")[0] == 404


def test_prefilter_drops_unmatched_events_only_when_asked_to():
    unmatched_event = refund_event("u-1", subject="Hello there")
    forwarding_service = service_module.RefundDeskWebhookService(
        on_outbound_message=lambda message: None
    ).start()
    filtering_service = service_module.RefundDeskWebhookService(
        on_outbound_message=lambda message: None, drop_events_no_rule_matches=True
    ).start()
    try:
        assert post_event(forwarding_service, unmatched_event)[1]["forwarded"] is True
        status_code, response_body = post_event(filtering_service, unmatched_event)
        assert (status_code, response_body["forwarded"]) == (200, False)
        assert post_event(filtering_service, refund_event("r-1"))[1]["forwarded"] is True
        forwarding_service.running_procedure.wait_until_idle()
        assert [
            event["id"] for event in forwarding_service.running_procedure.archived_events()
        ] == ["u-1"]
    finally:
        forwarding_service.stop()
        filtering_service.stop()


def test_serialized_prefilter_reports_which_rules_would_match(refund_desk_service):
    prefilter = service_module.SerializedRulePrefilter.from_running_procedure(
        refund_desk_service.running_procedure
    )
    urgent_refund = refund_event("x", sender="bob@example.org", subject="URGENT lawyer refund")
    assert prefilter.rules_that_would_match(urgent_refund) == [
        "urgent_escalation",
        "refund_request",
    ]
    assert prefilter.rules_that_would_match(refund_event("y", subject="Hi")) == []


def test_dogwood_limit_allows_three_outbound_messages_in_twenty_four_hours(tmp_path):
    unpaced_procedure_path = tmp_path / "unpaced_refund_desk.tac"
    unpaced_procedure_path.write_text(
        EXAMPLE_PROCEDURE_PATH.read_text().replace('email = {pace = "1m"}', "email = {}")
    )
    dispatched_messages = []
    service = service_module.RefundDeskWebhookService(
        procedure_path=unpaced_procedure_path, on_outbound_message=dispatched_messages.append
    ).start()
    try:
        for index in range(5):
            post_event(service, refund_event(f"d-{index}", sender=f"u{index}@example.org"))
        assert wait_for(lambda: service.running_procedure.wait_until_idle(0.5))
        time.sleep(0.5)
        assert [message["id"] for message in dispatched_messages] == [
            "refund-reply-d-0",
            "refund-reply-d-1",
            "refund-reply-d-2",
        ]
    finally:
        service.stop()


def test_timer_fires_a_digest_of_archived_events_through_the_outbox(tmp_path):
    fast_timer_procedure_path = tmp_path / "fast_timer_refund_desk.tac"
    fast_timer_procedure_path.write_text(
        EXAMPLE_PROCEDURE_PATH.read_text().replace(
            'every = "1d",\n    at = "08:00",\n    timezone = "America/Los_Angeles",',
            'every = "1s",',
        )
    )
    dispatched_messages = []
    service = service_module.RefundDeskWebhookService(
        procedure_path=fast_timer_procedure_path, on_outbound_message=dispatched_messages.append
    ).start()
    try:
        post_event(service, refund_event("t-1", subject="Hello there"))
        assert wait_for(lambda: len(dispatched_messages) >= 1)
        assert dispatched_messages[0]["to"] == "support-lead@example.com"
        assert dispatched_messages[0]["body"].endswith(": 1")
    finally:
        service.stop()


def test_sigterm_stops_the_service_gracefully_after_dispatching_messages():
    service_process = subprocess.Popen(
        [sys.executable, str(SERVICE_SCRIPT_PATH), "--port", "0"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        cwd=REPOSITORY_ROOT,
    )
    try:
        listening_line = json.loads(service_process.stdout.readline())
        port = listening_line["listening"]["port"]

        assert post_event(SimpleNamespace(port=port), refund_event("s-1"))[0] == 202
        outbound_line = json.loads(service_process.stdout.readline())
        assert outbound_line["outbound"]["id"] == "refund-reply-s-1"
        service_process.send_signal(signal.SIGTERM)
        assert json.loads(service_process.stdout.readline()) == {"stopped": True}
        assert service_process.wait(timeout=20) == 0
    finally:
        if service_process.poll() is None:
            service_process.kill()


def test_example_specifications_pass_under_the_behave_runner():
    from tactus.testing.test_runner import TactusTestRunner
    from tactus.validation import TactusValidator

    validation_result = TactusValidator().validate(EXAMPLE_PROCEDURE_PATH.read_text())
    runner = TactusTestRunner(EXAMPLE_PROCEDURE_PATH, mock_tools={}, mocked=True)
    runner.setup(validation_result.registry.gherkin_specifications)
    try:
        test_result = runner.run_tests(parallel=False)
    finally:
        runner.cleanup()
    assert test_result.total_scenarios == 2
    assert test_result.failed_scenarios == 0
