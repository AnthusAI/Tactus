Feature: Agent turn output is plain text unless the agent declares its own output schema
  As a procedure author
  I want a procedure's output schema to stay separate from my agents
  So that result.output of an agent turn is the agent's text

  Scenario: An agent without an output schema returns text when the procedure declares outputs
    Given a mocked procedure whose output is "reply" and whose agent declares no output
    And the mocked agent says:
      """
      {"reply": "Hello"}
      """
    When the agent output procedure runs
    Then the agent result output is the text:
      """
      {"reply": "Hello"}
      """

  Scenario: An agent with its own output schema keeps structured output
    Given a mocked procedure whose output is "reply" and whose agent declares output "verdict"
    And the mocked agent returns the data verdict "approved"
    When the agent output procedure runs
    Then the agent result output is a table with verdict "approved"
