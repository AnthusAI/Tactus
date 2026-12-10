"""Makes a hosted runtime write its policy decisions to the host's log.

Hosts such as Lambda and AgentCore start Python at the WARNING level, which drops the INFO
lines the policy layer writes for each denial. Every hosted handler calls this once, so a
denial shows in CloudWatch as a `[POLICY] deny ...` line with its deciding rules.
"""

import logging


def send_policy_decisions_to_the_host_log() -> None:
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("tactus.policy").setLevel(logging.INFO)
