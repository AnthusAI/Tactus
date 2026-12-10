import logging
from types import SimpleNamespace

from tactus.adapters.aws_durable.approval_channel import ApprovalDispatcher, ApprovalNotice
from tactus.adapters.aws_durable.human_callbacks import durable_execution_arn


def test_the_approval_log_line_names_the_waiting_execution(caplog):
    caplog.set_level(logging.INFO, logger="tactus.adapters.aws_durable.approval_channel")
    arn = "arn:aws:lambda:us-east-2:1:function:f:1/durable-execution/e/1"
    execution_context = SimpleNamespace(
        durable_context=SimpleNamespace(state=SimpleNamespace(durable_execution_arn=arn))
    )
    assert durable_execution_arn(execution_context) == arn
    ApprovalDispatcher().dispatch(
        ApprovalNotice(
            callback_id="cb-1",
            procedure_id="p",
            step_name="s",
            request_type="approval",
            message="Approve?",
            execution_arn=arn,
        )
    )
    assert f"execution={arn} callback_id=cb-1" in caplog.text


def test_no_arn_is_reported_when_the_context_has_none():
    assert durable_execution_arn(SimpleNamespace(durable_context=object())) is None
