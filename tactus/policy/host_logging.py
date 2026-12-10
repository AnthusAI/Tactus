"""Makes a hosted runtime write its policy decisions to the host's log.

Hosts such as Lambda and AgentCore start Python at the WARNING level, which drops the INFO
lines the policy layer writes for each denial. Every hosted handler calls this once, so a
denial shows in CloudWatch as a `[POLICY] deny ...` line with its deciding rules.
"""

import logging


def send_policy_decisions_to_the_host_log() -> None:
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("tactus.policy").setLevel(logging.INFO)
    # Each short run's outcome line ("session <id> outcome: ...") is the only record of the
    # reply on a queue-driven function, so it is shown at the host's default level too.
    logging.getLogger("tactus.session.lambda_handler").setLevel(logging.INFO)
    from tactus.policy import runtime_installation

    runtime_installation.log_absent_tools_warning_once_per_process = True
