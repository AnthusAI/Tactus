Feature: tactus doctor reports whether this machine is ready
  As a new user, I want one command that says what is installed and what is
  missing, so that I can fix setup problems before my first run.

  Scenario: Doctor reports every section without failing on warnings
    When I run "tactus doctor"
    Then the command should succeed
    And the output should show "Install"
    And the output should show "Extras"
    And the output should show "Docker"
    And the output should show "Keys"
    And the output should show "Storage"
