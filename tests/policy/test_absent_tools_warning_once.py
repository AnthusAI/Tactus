import logging

from tactus.policy import runtime_installation

OPERATOR_POLICY = """
@id("baseline")
permit (principal, action, resource);

@id("no_wire_transfers")
forbid (principal, action == Tactus::Action::"wire_transfer", resource);
"""


def test_a_host_logs_the_absent_tools_warning_once_per_process(caplog, monkeypatch):
    monkeypatch.setattr(runtime_installation, "_absent_tools_warnings_already_logged", set())
    monkeypatch.setattr(runtime_installation, "log_absent_tools_warning_once_per_process", True)
    caplog.set_level(logging.WARNING, logger=runtime_installation.logger.name)
    for _ in range(3):
        runtime_installation.operator_policy_fitted_to_actions(OPERATOR_POLICY, [])
    assert len([r for r in caplog.records if "names tools" in r.getMessage()]) == 1


def test_the_cli_logs_the_absent_tools_warning_every_time(caplog, monkeypatch):
    monkeypatch.setattr(runtime_installation, "log_absent_tools_warning_once_per_process", False)
    caplog.set_level(logging.WARNING, logger=runtime_installation.logger.name)
    for _ in range(2):
        runtime_installation.operator_policy_fitted_to_actions(OPERATOR_POLICY, [])
    assert len([r for r in caplog.records if "names tools" in r.getMessage()]) == 2
