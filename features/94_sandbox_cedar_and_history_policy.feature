Feature: Cedar policy engine and history-aware rules
  As a Tactus operator
  I want to write sandbox policy in Cedar and to limit actions by what a run has already done
  So that I can cap how often a procedure acts and stop it exfiltrating data it has read

  # The egress scenarios below drive the policy decision point the way the egress
  # gateway calls it: one egress.request decision per outbound request, then its outcome.

  # Cedar policy engine (tcts-6174e7)

  Scenario: Cedar permit and forbid are enforced
    Given a sandbox broker with the Cedar policy:
      """
      @id("echo-allowed")
      permit(principal, action == Action::"tool.call", resource == Tool::"host.echo");

      @id("ping-forbidden")
      @description("Pinging the host is not allowed")
      forbid(principal, action == Action::"tool.call", resource == Tool::"host.ping");
      permit(principal, action == Action::"tool.call", resource == Tool::"host.ping");
      """
    When the procedure calls the host tool "host.echo"
    Then the broker call succeeds
    When the procedure calls the host tool "host.ping"
    Then the broker call fails with error type "PolicyDenied"
    And the error carries the rule "ping-forbidden" described as "Pinging the host is not allowed"

  Scenario: Cedar engine selected without the extra
    Given a policy file containing:
      """
      engine: cedar
      cedar:
        policies: |
          permit(principal, action, resource);
      """
    And the Cedar extra is not installed
    When a sandboxed run starts with that policy
    Then the run fails before the procedure executes
    And the run error names the extra "tactus[cedar]"

  Scenario: A Cedar policy that does not match the Tactus schema is rejected
    Given a policy file containing:
      """
      engine: cedar
      cedar:
        policies: |
          permit(principal, action == Action::"shell.exec", resource);
      """
    When a sandboxed run starts with that policy
    Then the run fails before the procedure executes

  Scenario: Core has no Cedar dependency
    Given Tactus with only its core dependencies importable
    When a procedure with the built-in engine makes a host tool call
    Then the call succeeds and no Cedar package is imported

  # Rate-capped actions (tcts-6fa0be)

  Scenario: Calls beyond the cap are denied
    Given a policy decision point with the Cedar policy capping slack posts at 3 per 10 minutes
    When sandboxed code makes 4 posts to "slack" within the window
    Then the first 3 posts are permitted
    And post 4 is denied by rule "slack-post-cap" described as "At most 3 Slack posts per 10 minutes"

  Scenario: Refused attempts do not consume the quota
    Given a policy decision point with the Cedar policy capping slack posts at 3 per 10 minutes
    And sandboxed code has made 6 posts to "slack" within the window
    When 10 minutes pass
    And sandboxed code makes 1 post to "slack" within the window
    Then the first 1 posts are permitted

  Scenario: Failed upstream calls do not count
    Given a policy decision point with the Cedar policy capping slack posts at 3 per 10 minutes
    And the destination rejected 5 posts to "slack" with an error
    When sandboxed code makes 3 posts to "slack" within the window
    Then the first 3 posts are permitted

  # Order-dependent rules (tcts-3a16fc)

  Scenario: Egress is denied after a sensitive tool was used
    Given a policy decision point with the Cedar policy forbidding posts after "read_secrets"
    And the tool "read_secrets" has been called successfully
    When sandboxed code makes 1 post to "slack" within the window
    Then post 1 is denied by rule "no-exfiltration-after-secrets" described as "No outbound posts once secrets were read"

  Scenario: Egress is allowed before the sensitive tool is used
    Given a policy decision point with the Cedar policy forbidding posts after "read_secrets"
    When sandboxed code makes 1 post to "slack" within the window
    Then the first 1 posts are permitted

  # Durable policy history (tcts-9f5800)

  Scenario: Quota persists across a human-in-the-loop pause
    Given a durable policy decision point with the Cedar policy capping slack posts at 3 per 10 minutes
    And sandboxed code makes 3 posts to "slack" within the window
    When the procedure suspends for approval and later resumes within the window
    And sandboxed code makes 1 post to "slack" within the window
    Then post 1 is denied by rule "slack-post-cap" described as "At most 3 Slack posts per 10 minutes"

  Scenario: Replay does not double-count
    Given a durable policy decision point with the Cedar policy capping slack posts at 3 per 10 minutes
    And sandboxed code makes 2 posts to "slack" within the window
    When the procedure resumes and the completed posts are reported again
    Then the rebuilt history counts 2 posts
