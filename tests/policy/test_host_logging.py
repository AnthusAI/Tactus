import logging

from tactus.policy.host_logging import send_policy_decisions_to_the_host_log


def test_policy_decisions_and_short_run_outcomes_reach_a_host_that_logs_warnings_only():
    send_policy_decisions_to_the_host_log()
    assert logging.getLogger("tactus.policy").isEnabledFor(logging.INFO)
    assert logging.getLogger("tactus.session.lambda_handler").isEnabledFor(logging.INFO)
