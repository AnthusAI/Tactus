Feature: Dogwood operator policy alongside the author's policy
  Whoever runs a procedure can supply their own Dogwood policy. An action runs
  only when the operator's policy and the author's Policy block both allow it.
  The two are asked separately and never merged into one rule set.

  Background:
    Given a support procedure with the tools refund, send_email and done
    And the author's policy is:
      """
      @id("baseline")
      permit (principal, action, resource);

      @id("one_refund_per_order")
      forbid (principal, action == Tactus::Action::"refund", resource)
      when temporal {
          formerly within 24h Tactus::Action::"refund"::response{ input.order_id: context.input.order_id }
      };

      @id("no_email")
      forbid (principal, action == Tactus::Action::"send_email", resource);
      """
    And the operator's policy, passed through the Python API, is:
      """
      @id("baseline")
      permit (principal, action, resource);

      @id("refund_cap")
      forbid (principal, action == Tactus::Action::"refund", resource)
      when { context.input.amount.greaterThan(decimal("100.0")) };

      @id("no_refunds_after_an_email_attempt")
      forbid (principal, action == Tactus::Action::"refund", resource)
      when temporal { formerly within 1h Tactus::Action::"send_email"::request{} };
      """

  Scenario: The operator denies what the author permits
    Given the support agent will call refund with {"order_id": "A100", "amount": 5000}
    And the support agent will call done with {"reason": "Refused"}
    When the support procedure runs
    Then the support run succeeds
    And the refund tool ran 0 time
    And call 1 to refund was denied overall
    And call 1 to refund was allowed by the author layer's rule "baseline"
    And call 1 to refund was denied by the operator layer's rule "refund_cap"
    And the decision on call 1 to refund reads "Policy deny refund (operator: refund_cap)"

  Scenario: Both layers allow
    Given the support agent will call refund with {"order_id": "A100", "amount": 50}
    And the support agent will call done with {"reason": "Refunded"}
    When the support procedure runs
    Then the refund tool ran 1 time
    And call 1 to refund was allowed overall
    And call 1 to refund was allowed by the operator layer's rule "baseline"
    And call 1 to refund was allowed by the author layer's rule "baseline"

  Scenario: The author denies what the operator permits
    Given the support agent will call refund with {"order_id": "A100", "amount": 50}
    And the support agent will call refund with {"order_id": "A100", "amount": 50}
    And the support agent will call done with {"reason": "Refunded once"}
    When the support procedure runs
    Then the refund tool ran 1 time
    And call 2 to refund was denied overall
    And call 2 to refund was allowed by the operator layer's rule "baseline"
    And call 2 to refund was denied by the author layer's rule "one_refund_per_order"
    And the decision on call 2 to refund reads "Policy deny refund (author: one_refund_per_order)"

  Scenario: A denial by both layers names both, operator first
    Given the support agent will call refund with {"order_id": "A100", "amount": 50}
    And the support agent will call refund with {"order_id": "A100", "amount": 5000}
    When the support procedure runs
    Then call 2 to refund was denied overall
    And the decision on call 2 to refund reads "Policy deny refund (operator: refund_cap; author: one_refund_per_order)"

  Scenario: Both layers see a request that only one layer denied
    Given the support agent will call send_email with {"to": "a@example.com", "body": "hi"}
    And the support agent will call refund with {"order_id": "B200", "amount": 20}
    When the support procedure runs
    Then the send_email tool ran 0 time
    And call 1 to send_email was denied by the author layer's rule "no_email"
    And call 1 to send_email was allowed by the operator layer's rule "baseline"
    And the refund tool ran 0 time
    And call 1 to refund was denied by the operator layer's rule "no_refunds_after_an_email_attempt"

  Scenario: An operator policy from a file
    Given an operator policy file "operator.dw" containing:
      """
      @id("baseline")
      permit (principal, action, resource);

      @id("tiny_refunds_only")
      forbid (principal, action == Tactus::Action::"refund", resource)
      when { context.input.amount.greaterThan(decimal("10.0")) };
      """
    And the operator's policy, passed through the Python API, is:
      """
      """
    And the runtime is given the operator policy file "operator.dw"
    And the support agent will call refund with {"order_id": "C300", "amount": 20}
    When the support procedure runs
    Then the refund tool ran 0 time
    And call 1 to refund was denied by the operator layer's rule "tiny_refunds_only"

  Scenario: A missing operator policy file stops the run before anything executes
    Given the operator's policy, passed through the Python API, is:
      """
      """
    And the runtime is given the operator policy file "missing.dw"
    And the support agent will call refund with {"order_id": "A100", "amount": 50}
    When the support procedure runs
    Then the support run fails with "could not be read"
    And the refund tool ran 0 time

  Scenario: A broken operator policy names the operator layer in its error
    Given the operator's policy, passed through the Python API, is:
      """
      @id("refund_cap")
      forbid (principal, action == Tactus::Action::"refund", resource)
      when { context.input.amount > 100 };
      """
    And the support agent will call refund with {"order_id": "A100", "amount": 50}
    When the support procedure runs
    Then the support run fails with "Policy error in operator policy"
    And the refund tool ran 0 time

  Scenario: An operator policy applies on its own when the procedure has no Policy block
    Given the author's Policy block is removed
    And the support agent will call refund with {"order_id": "A100", "amount": 5000}
    And the support agent will call send_email with {"to": "a@example.com", "body": "hi"}
    When the support procedure runs
    Then the refund tool ran 0 time
    And call 1 to refund has a decision from only the operator layer
    And the send_email tool ran 1 time

  Scenario: Rules about tools the procedure does not have
    Given the operator's policy, passed through the Python API, is:
      """
      @id("baseline")
      permit (principal, action, resource);

      @id("wire_cap")
      forbid (principal, action == Tactus::Action::"wire_transfer", resource)
      when { context.input.amount > 5 };

      @id("email_needs_approval")
      forbid (principal, action == Tactus::Action::"send_email", resource)
      unless temporal { formerly within 1h Tactus::Action::"manager_approval"::response{} };
      """
    And the author's Policy block is removed
    And the support agent will call send_email with {"to": "a@example.com", "body": "hi"}
    And the support agent will call refund with {"order_id": "A100", "amount": 20}
    When the support procedure runs
    Then the support run succeeds
    And a policy warning says "Operator policy names tools this procedure does not have: wire_transfer, manager_approval. Set aside for this run: wire_cap."
    And the send_email tool ran 0 time
    And call 1 to send_email was denied by the operator layer's rule "email_needs_approval"
    And the refund tool ran 1 time
