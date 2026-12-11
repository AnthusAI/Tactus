Feature: Every run has an id, and a rerun never replays a finished run's result

  Background:
    Given a Tactus project folder
    And a procedure that adds up 1 to n with a saved step

  Scenario: A rerun with different inputs computes its own result
    When I run the procedure with n=1
    And I run the procedure with n=5
    Then the first run printed the result 1
    And the second run printed the result 15
    And the two runs printed different run ids

  Scenario: Runs are listed with their ids
    When I run the procedure with n=1
    And I run the procedure with n=5
    And I list the runs
    Then the run list shows both run ids as COMPLETED

  Scenario: Runs are written as traces that the trace commands find
    When I run the procedure with n=3
    And I show the trace of the first run
    Then the trace shows the saved step at the line of the checkpoint call

  Scenario: Resuming a finished run shows its result without running it again
    When I run the procedure with n=4
    And I resume the first run
    Then the output should show "already completed"
    And the output should show "10"

  Scenario: A failed run is retried by the same command and replaced when inputs change
    Given a procedure that fails when asked to
    When I run the failing procedure with fail=true
    And I run the failing procedure with fail=true
    Then the second run resumed the first run
    When I run the failing procedure with fail=false
    Then the output should show "new run"
    And the command should succeed

  Scenario: The state file says COMPLETED when the run is done
    When I run the procedure with n=2
    Then the saved procedure state says COMPLETED

  Scenario: Resuming a failed run by id retries it under the same run id
    Given a procedure that fails when asked to
    When I run the failing procedure with fail=true
    And I resume the first run
    Then the output should show "Resuming run"
    And the resumed run kept the first run's id
