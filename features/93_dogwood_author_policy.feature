Feature: Dogwood author policy on agent tool calls
  A procedure author writes a Dogwood policy in the procedure file, and the
  runtime checks every tool call an agent makes against it before the tool runs.

  Background:
    Given a greeter procedure with the tools say_hello, send_email and done

  Scenario: An inline Policy block forbids a tool
    Given the greeter's policy is:
      """
      @id("baseline")
      permit (principal, action, resource);

      @id("no_email")
      forbid (principal, action == Tactus::Action::"send_email", resource);
      """
    And the greeter agent will call send_email with {"to": "a@example.com", "body": "hi"}
    And the greeter agent will call done with {"reason": "Tried"}
    When the greeter procedure runs
    Then the greeter run succeeds
    And the policy denied send_email by rule "no_email"
    And the send_email tool was not invoked
    And the done tool was invoked

  Scenario: Forbid overrides permit
    Given the greeter's policy is:
      """
      @id("allow_email")
      permit (principal, action == Tactus::Action::"send_email", resource);

      @id("models")
      permit (principal, action in Tactus::Action::"Model", resource);

      @id("no_email")
      forbid (principal, action == Tactus::Action::"send_email", resource);
      """
    And the greeter agent will call send_email with {"to": "a", "body": "b"}
    When the greeter procedure runs
    Then the policy denied send_email by rule "no_email"

  Scenario: Nothing permits the call
    Given the greeter's policy is:
      """
      @id("greet")
      permit (principal, action == Tactus::Action::"say_hello", resource);

      @id("models")
      permit (principal, action in Tactus::Action::"Model", resource);
      """
    And the greeter agent will call done with {"reason": "Finished"}
    When the greeter procedure runs
    Then the policy denied done saying "no rule permits Tactus::Action::\"done\""

  Scenario: A condition on the tool's input decides
    Given the greeter's policy is:
      """
      @id("baseline")
      permit (principal, action, resource);

      @id("internal_email_only")
      forbid (principal, action == Tactus::Action::"send_email", resource)
      unless { context.input.to like "*@example.com" };
      """
    And the greeter agent will call send_email with {"to": "ryan@example.com", "body": "hi"}
    And the greeter agent will call send_email with {"to": "x@elsewhere.org", "body": "hi"}
    When the greeter procedure runs
    Then the policy allowed send_email by rule "baseline"
    And the policy denied send_email by rule "internal_email_only"
    And the send_email tool was invoked 1 time

  Scenario: A rule depends on an earlier tool call in the same run
    Given the greeter's policy is:
      """
      @id("baseline")
      permit (principal, action, resource);

      @id("greet_only_once")
      forbid (principal, action == Tactus::Action::"say_hello", resource)
      when temporal { formerly within 1h Tactus::Action::"say_hello"::response{} };
      """
    And the greeter agent will call say_hello with {"name": "Ryan"}
    And the greeter agent will call say_hello with {"name": "Ryan"}
    When the greeter procedure runs
    Then the policy denied say_hello by rule "greet_only_once"
    And the say_hello tool was invoked 1 time

  Scenario: A call with an undeclared input field is denied
    Given the greeter's policy is:
      """
      @id("baseline")
      permit (principal, action, resource);
      """
    And the greeter agent will call say_hello with {"name": "Ryan", "cc": "boss"}
    When the greeter procedure runs
    Then the policy denied say_hello saying "input field \"cc\" is not declared by the tool"

  Scenario: A policy that names a tool the procedure does not have stops the run
    Given the greeter's policy is:
      """
      @id("baseline")
      permit (principal, action, resource);

      @id("no_email")
      forbid (principal, action == Tactus::Action::"send_emial", resource);
      """
    And the greeter agent will call say_hello with {"name": "Ryan"}
    When the greeter procedure runs
    Then the greeter run fails with "unrecognized action `Tactus::Action::\"send_emial\"`"
    And no policy decision was recorded

  Scenario: The policy can come from a file beside the procedure
    Given a policy file "greeter.dw" beside the procedure containing:
      """
      @id("baseline")
      permit (principal, action, resource);

      @id("no_email")
      forbid (principal, action == Tactus::Action::"send_email", resource);
      """
    And the greeter's Policy block is 'Policy { from = "greeter.dw" }'
    And the greeter agent will call send_email with {"to": "a", "body": "b"}
    When the greeter procedure runs
    Then the policy denied send_email by rule "no_email"

  Scenario: A procedure without a Policy block is unchanged
    Given the greeter agent will call send_email with {"to": "a", "body": "b"}
    When the greeter procedure runs
    Then the greeter run succeeds
    And the send_email tool was invoked 1 time
    And no policy decision was recorded
