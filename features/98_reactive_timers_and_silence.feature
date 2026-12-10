Feature: On.timer and On.silence rules on the procedure clock
  As a procedure author
  I want scheduled digests and missing-event alarms driven by the procedure's own clock
  So that a reactive procedure acts on wall-clock schedules without busy-polling

  Scenario: A daily timer fires at the scheduled local time and exposes last_fired for the archive digest
    Given a simulated-clock reactive procedure with a daily 08:00 America/Los_Angeles digest timer started at 2026-05-04T20:00:00Z
    And two unmatched emails arrive one simulated minute after the start
    When the simulated procedure clock advances to 2026-05-05T08:00:00 America/Los_Angeles
    Then the digest timer handler fired once with scheduled_for "2026-05-05T08:00:00-07:00"
    And the digest handler read 2 archived events since its last_fired of "2026-05-04T20:00:00+00:00"

  Scenario: A silence rule stays quiet while heartbeats arrive every ten minutes
    Given a simulated-clock reactive procedure with a 15 minute heartbeat silence rule started at 2026-05-04T10:00:00Z
    When a heartbeat event arrives every 10 simulated minutes for 6 beats
    Then the heartbeat silence handler has not fired

  Scenario: A silence rule fires once when 15 minutes pass without a heartbeat
    Given a simulated-clock reactive procedure with a 15 minute heartbeat silence rule started at 2026-05-04T10:00:00Z
    When a heartbeat event arrives after 10 simulated minutes
    And 15 simulated minutes pass without another heartbeat
    Then the heartbeat silence handler fired once with quiet_for "15m"

  Scenario: Validation rejects a malformed timer schedule
    Given a reactive procedure file with an On.timer rule using at = "8am" and timezone = "Mars/Base"
    When the timer procedure file is validated for schedule problems
    Then the schedule validation errors mention an invalid at and an unknown time zone

  Scenario: A restarted run neither double-fires nor loses the digest cursor
    Given a disk-backed simulated-clock digest procedure that fired its 08:00 digest before being stopped
    When the digest procedure is restarted one simulated hour later and a further simulated day passes
    Then the restarted run fired only the next day's digest with the earlier firing as last_fired
