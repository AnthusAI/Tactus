Feature: Event-driven reactive procedures
  As a procedure author
  I want a running reactive procedure to handle events one at a time, in order
  So that a procedure can work an inbox without a dummy body function

  Scenario: Procedure { mode = "reactive" } does not require a dummy body function
    Given a reactive procedure file with an Inbox, an On.event rule and no body function
    When the reactive procedure file is validated
    Then reactive validation succeeds
    And the procedure is in reactive mode

  Scenario: A refund email is handled by the matching rule
    Given a running reactive procedure with an On.event rule for refund requests
    When an email with the subject "Refund please" is sent into the running procedure
    Then the refund handler ran once for that email

  Scenario: An event no rule matches is archived
    Given a running reactive procedure with an On.event rule for refund requests
    When an email with the subject "Hello there" is sent into the running procedure
    Then no handler ran
    And the event appears in the archive

  Scenario: Events are handled serially in arrival order and Stop halts later rules
    Given a running reactive procedure with two matching On.event rules where the first returns Stop
    When two events are sent into the running procedure
    Then the events were handled in arrival order
    And only the first rule ran for each event

  Scenario: Stopping a reactive procedure finishes the handler in flight
    Given a running reactive procedure whose handler is blocked on event "m-1041"
    When stop is requested on the running procedure
    And the handler is released
    Then the handler for "m-1041" finished cleanly before the procedure exited

  Scenario: A handler paused for approval keeps its checkpoints until it completes
    Given a running reactive procedure whose handler calls Human.approve
    When an event triggers the handler and approval is pending
    Then the handler's checkpoints are preserved while paused
    When approval resumes the handler
    Then the handler completes and its checkpoints are cleared

  Scenario: Handling many events keeps memory flat
    Given a running reactive procedure whose handler calls a tool and a checkpoint
    When 2000 events are handled after a warm-up
    Then heap growth stays under the flat-memory limit
