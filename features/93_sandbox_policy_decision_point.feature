Feature: Sandbox policy decision point
  As a Tactus operator
  I want every privileged action a sandboxed procedure takes through the broker checked by one policy
  So that what a procedure may do is a single reviewable statement and refusals say why

  # Default policy preserves behavior (tcts-edc7a5)

  Scenario: Existing allow-listed host tool still works
    Given a sandbox broker with no policy file
    When the procedure calls the host tool "host.echo"
    Then the broker call succeeds

  Scenario: Host tool outside the allow list is still refused
    Given a sandbox broker with no policy file
    When the procedure calls the host tool "host.delete_everything"
    Then the broker call fails with error type "ToolNotAllowed"

  Scenario: Configured model call still works
    Given a sandbox broker with no policy file
    When an agent takes a turn with the model "gpt-4o-mini"
    Then the broker call succeeds

  # Policy validation fails closed (tcts-b50bc7)

  Scenario: Malformed policy file
    Given a policy file containing:
      """
      rules:
        - id: broken
          effect: forbid
          action: [tool.call
      """
    When a sandboxed run starts with that policy
    Then the run fails before the procedure executes
    And the run error mentions the policy file and line 4

  Scenario: Policy names an unknown action
    Given a policy file containing:
      """
      rules:
        - id: no-shell
          effect: forbid
          action: shell.exec
      """
    When a sandboxed run starts with that policy
    Then the run fails before the procedure executes
    And the run error lists the valid actions

  Scenario: Policy can be checked without running
    Given a policy file containing:
      """
      rules:
        - id: no-ping
          effect: forbid
          action: tool.call
          resource: {tool: host.ping}
      """
    When the operator runs sandbox policy validation
    Then the validation reports the policy is valid

  Scenario: An invalid policy is reported by validation
    Given a policy file containing:
      """
      rules:
        - id: no-ping
          effect: block
      """
    When the operator runs sandbox policy validation
    Then the validation reports the policy is invalid

  # Policy-enforced actions (tcts-84d56b)

  Scenario: Forbidden tool call is denied with the rule's identity
    Given a sandbox broker with the policy:
      """
      rules:
        - id: no-ping
          effect: forbid
          description: Pinging the host is not needed by this procedure
          action: tool.call
          resource: {tool: host.ping}
      """
    When the procedure calls the host tool "host.ping"
    Then the broker call fails with error type "PolicyDenied"
    And the error carries the rule "no-ping" described as "Pinging the host is not needed by this procedure"

  Scenario: Forbid overrides permit
    Given a sandbox broker with the policy:
      """
      default: deny
      rules:
        - id: echo-allowed
          effect: permit
          action: tool.call
          resource: {tool: "host.*"}
        - id: echo-forbidden
          effect: forbid
          action: tool.call
          resource: {tool: host.echo}
      """
    When the procedure calls the host tool "host.echo"
    Then the broker call fails with error type "PolicyDenied"
    And the error carries the rule "echo-forbidden"

  Scenario: Forbidden MCP tool call is denied with the rule's identity
    Given a sandbox broker with the policy:
      """
      rules:
        - id: no-writes
          effect: forbid
          description: The filesystem server is read only here
          action: mcp.call_tool
          resource: {server: filesystem, tool: "write_*"}
      """
    When the procedure calls the MCP tool "write_file" on server "filesystem"
    Then the broker call fails with error type "PolicyDenied"
    And the error carries the rule "no-writes" described as "The filesystem server is read only here"

  # Policy decision audit (tcts-27a2b9)

  Scenario: Permit is recorded
    Given a sandbox broker with no policy file
    When the procedure calls the host tool "host.echo"
    Then the run's events include a "permit" decision for "tool.call" on "host.echo"

  Scenario: Deny is recorded with the rule
    Given a sandbox broker with the policy:
      """
      rules:
        - id: no-ping
          effect: forbid
          action: tool.call
          resource: {tool: host.ping}
      """
    When the procedure calls the host tool "host.ping"
    Then the run's events include a "deny" decision for "tool.call" on "host.ping" by rule "no-ping"

  Scenario: Model, host tool and MCP tool calls each get one decision
    Given a sandbox broker with no policy file
    When an agent takes a turn with the model "gpt-4o-mini"
    And the procedure calls the host tool "host.echo"
    And the procedure calls the MCP tool "read_file" on server "filesystem"
    Then the run's events include exactly one decision for each of "llm.chat, tool.call, mcp.call_tool"
