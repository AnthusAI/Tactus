Feature: Dogwood policy governs reactive events, timers and paced outbox sends
  As an operator running an always-on reactive procedure for months
  I want event.receive, timer.fire and dispatch-time outbox.send governed by Dogwood policy
  So that provenance and rate rules hold and policy history stays bounded

  Scenario: The outbox denies the fourth send at dispatch time under a three-per-day limit
    Given a governed policy desk whose policy allows 3 outbox sends within 24h
    When the governed policy desk queues 4 replies and a duplicate of the first reply id
    And the governed policy desk dispatches every queued reply one minute apart
    Then the governed policy desk delivered replies "reply-1, reply-2, reply-3"
    And the governed policy desk archived the reply "reply-4" as denied by rule "three_outbound_messages_per_day"
    And a governed policy desk rule saw a "send_denied" event from source "outbox" for "reply-4"

  Scenario: event.receive is recorded before the handler so a provenance rule denies the send
    Given a governed policy desk whose policy forbids outbox sends within 5m of an untrusted event
    When an event from source "untrusted_webhook" with kind "form" arrives at the governed policy desk
    And the governed policy desk dispatches every queued reply one minute apart
    Then the governed policy desk delivered no replies
    And the governed policy desk recorded event.receive with source "untrusted_webhook" and kind "form"

  Scenario: timer.fire is decided before a timer handler runs
    Given a Dogwood policy that allows one digest timer firing per hour
    When the digest timer asks to fire twice within the hour
    Then the first digest firing is allowed
    And the second digest firing is denied by rule "one_digest_per_hour"

  Scenario: Window pruning keeps history bounded with verdicts identical to the full history
    Given author and operator Dogwood policies whose longest temporal window is 24h
    When 2000 randomized policy events occur over simulated weeks with periodic pruning
    Then history older than the longest window plus a safety margin was pruned
    And every pruned verdict matches an unpruned authorizer

  Scenario: An unbounded temporal rule warns at load time and disables pruning
    Given a reactive policy whose temporal rule "open_ended" has no within window
    When the reactive procedure loads its policy
    Then a warning says the history cannot be pruned because of rule "open_ended"
    And no policy history is pruned
