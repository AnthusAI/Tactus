import json

from aws_durable_execution_sdk_python.lambda_service import OperationStatus

from tests.adapters.aws_durable.support import (
    ApprovalAnswerer,
    build_handler,
    run_answering_approvals,
    step_names,
)

APPROVAL_PROCEDURE = """
Procedure {
    output = { approved = field.boolean{required = true}, before = field.number{required = true} },
    function(input)
        local before = Step.checkpoint(function() return 7 end)
        local approved = Human.approve({
            message = "Ship it?",
            timeout = 3600,
            default = false,
            action_key = "release.ship",
            response_schema = { type = "boolean" },
        })
        return { approved = approved, before = before }
    end
}
"""

SHORT_TIMEOUT_PROCEDURE = APPROVAL_PROCEDURE.replace("timeout = 3600", "timeout = 2")

SCHEMA_INPUT_PROCEDURE = """
Procedure {
    output = { ticket = field.string{required = true} },
    function(input)
        local answer = Human.input({
            message = "Ticket id?",
            response_schema = {
                type = "object",
                required = {"ticket"},
                properties = { ticket = { type = "string" } },
            },
        })
        return { ticket = answer.ticket }
    end
}
"""

SELECT_PROCEDURE = """
Procedure {
    output = { choice = field.string{required = true} },
    function(input)
        local choice = Human.select({message = "Pick", options = {"red", "blue"}})
        return { choice = choice }
    end
}
"""


def test_callback_success_resumes_with_the_answer_and_dispatches_action_metadata():
    answerer = ApprovalAnswerer(lambda notice: {"approved": True})
    handler = build_handler(APPROVAL_PROCEDURE, operation_registry=answerer.registry())

    result = run_answering_approvals(handler, answerer)

    assert result.status.value == "SUCCEEDED", result.error
    assert json.loads(result.result) == {"approved": True, "before": 7}
    assert len(answerer.notices) == 1
    notice = answerer.notices[0]
    assert notice.callback_id
    assert notice.action_key == "release.ship"
    assert notice.message == "Ship it?"
    assert notice.request_type == "approval"
    assert notice.timeout_seconds == 3600
    assert notice.response_schema == {"type": "boolean"}
    assert notice.expires_at is not None
    assert step_names(result)[0] == "00000_explicit_checkpoint"
    callback_operations = [
        operation for operation in result.operations if operation.name == "00001_hitl_approval"
    ]
    assert callback_operations
    assert all(operation.status is OperationStatus.SUCCEEDED for operation in result.operations)


def test_callback_is_never_nested_inside_a_durable_step():
    answerer = ApprovalAnswerer(lambda notice: True)
    handler = build_handler(APPROVAL_PROCEDURE, operation_registry=answerer.registry())

    result = run_answering_approvals(handler, answerer)

    assert result.status.value == "SUCCEEDED", result.error
    top_level_names = [operation.name for operation in result.operations]
    assert "00001_hitl_approval" in top_level_names
    step_operation_types = {
        operation.name: operation.operation_type.value for operation in result.operations
    }
    assert step_operation_types["00001_hitl_approval"] != "STEP"


def test_unanswered_callback_times_out_with_the_default_value():
    answerer = ApprovalAnswerer(lambda notice: None)
    handler = build_handler(SHORT_TIMEOUT_PROCEDURE, operation_registry=answerer.registry())

    result = run_answering_approvals(handler, answerer)

    assert result.status.value == "SUCCEEDED", result.error
    assert json.loads(result.result) == {"approved": False, "before": 7}
    assert len(answerer.notices) == 1


def test_callback_payload_is_validated_against_the_response_schema():
    answerer = ApprovalAnswerer(lambda notice: {"ticket": "TICKET-1"})
    handler = build_handler(SCHEMA_INPUT_PROCEDURE, operation_registry=answerer.registry())

    result = run_answering_approvals(handler, answerer)

    assert result.status.value == "SUCCEEDED", result.error
    assert json.loads(result.result) == {"ticket": "TICKET-1"}


def test_callback_payload_that_violates_the_response_schema_fails_the_execution():
    answerer = ApprovalAnswerer(lambda notice: {"ticket": 42})
    handler = build_handler(SCHEMA_INPUT_PROCEDURE, operation_registry=answerer.registry())

    result = run_answering_approvals(handler, answerer)

    assert result.status.value == "FAILED"
    assert "response_schema" in result.error.message


def test_value_wrapper_and_select_options_are_dispatched_and_unwrapped():
    answerer = ApprovalAnswerer(lambda notice: {"value": "blue"})
    handler = build_handler(SELECT_PROCEDURE, operation_registry=answerer.registry())

    result = run_answering_approvals(handler, answerer)

    assert result.status.value == "SUCCEEDED", result.error
    assert json.loads(result.result) == {"choice": "blue"}
    assert answerer.notices[0].options
