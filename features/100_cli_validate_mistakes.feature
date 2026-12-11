Feature: tactus validate catches mistakes and explains them
  A file that is valid Lua but meaningless to Tactus must be rejected with the
  line, the problem and, where possible, a suggestion.

  Scenario: A misspelled block name is reported with a suggestion
    Given a Lua DSL file with content:
      """
      Proceduer {
        function(input) return {ok = true} end
      }
      """
    When I run "tactus validate" on the file
    Then the command should fail
    And the output should show "Unknown block 'Proceduer'"
    And the output should show "Did you mean 'Procedure'?"
    And the output should show ":1:1"

  Scenario: A misspelled field type is reported with a suggestion
    Given a Lua DSL file with content:
      """
      Procedure {
        input = { name = field.strng{required = true} },
        function(input) return {ok = true} end
      }
      """
    When I run "tactus validate" on the file
    Then the command should fail
    And the output should show "Unknown field type 'field.strng'"
    And the output should show "Did you mean 'field.string'?"

  Scenario: An unknown key in a Procedure block is reported
    Given a Lua DSL file with content:
      """
      Procedure {
        inputs = { name = field.string{required = true} },
        function(input) return {ok = true} end
      }
      """
    When I run "tactus validate" on the file
    Then the command should fail
    And the output should show "Unknown key 'inputs' in Procedure block"
    And the output should show "Did you mean 'input'?"

  Scenario: An undefined name is reported with a suggestion
    Given a Lua DSL file with content:
      """
      local search_web = Tool {
        description = "Search",
        input = {},
        function(args) return {} end
      }
      helper = Agent {
        provider = "openai",
        model = "gpt-4o-mini",
        system_prompt = "Help",
        tools = {serch_web}
      }
      Procedure { function(input) return {ok = true} end }
      """
    When I run "tactus validate" on the file
    Then the command should fail
    And the output should show "Undefined name 'serch_web'"
    And the output should show "Did you mean 'search_web'?"

  Scenario: A valid file reports what it declares and no placeholder values
    Given a Lua DSL file with content:
      """
      Procedure {
        output = { ok = field.boolean{required = true} },
        function(input) return {ok = true} end
      }
      """
    When I run "tactus validate" on the file
    Then the command should succeed
    And the output should show "is valid"
    And the output should show "Declared in this file"
    And the output should not show "N/A"
    And the output should not show "YAML"
