Feature: Reactive procedures receive events and send paced messages locally
  As a developer running reactive procedures locally
  I want deduplicated events from every local front door and a paced, durable outbox
  So that a procedure can run for months without handling or sending anything twice

  Scenario: Duplicate event ids are dropped when sent from Python
    Given a local desk procedure deduplicating on event id
    When the Python API sends two events with id "m-1041"
    Then the local desk handled the id "m-1041" exactly once

  Scenario: Duplicate event ids are dropped when sent through the named socket
    Given a local desk procedure listening on a named socket
    When the socket command sends two events with id "m-1041"
    Then the local desk handled the id "m-1041" exactly once

  Scenario: Duplicate event ids are dropped when piped as JSON lines
    Given a local desk procedure deduplicating on event id
    When two JSON lines with id "m-1041" are piped in and the input ends
    Then the piped run handled the id "m-1041" exactly once
    And the piped run stopped cleanly after draining

  Scenario: The outbox paces replies, deduplicates by id, and never blocks the handler
    Given a local desk procedure whose email channel is paced at one message per minute
    When handlers queue three replies and one duplicate of the first reply id
    Then all handlers finished while at most the first reply had left
    And the replies leave one minute apart in queue order
    And the duplicate reply id was dropped

  Scenario: A reply denied at dispatch time is archived and raised as an outbox event
    Given a local desk procedure whose dispatch authorization denies the reply for "m-2"
    When handlers queue replies for "m-1" and "m-2" and the dispatcher runs
    Then only the reply for "m-1" left
    And the denied reply was archived with rule id "rule-limit"
    And an event from source "outbox" reached a handler

  Scenario: A named file-backed run survives a restart
    Given a named local desk run with file storage that handled "m-1" and left reply "m-2" queued
    When the named local desk run is started again
    Then the earlier event id "m-1" is still deduplicated
    And the queued reply leaves after its pacing interval
