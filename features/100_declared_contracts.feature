Feature: Declared input and output contracts are enforced

  Background:
    Given no terminal input is available

  Scenario: A value outside a declared enum fails before the procedure runs
    Given a Lua DSL file with content:
      """
      Procedure {
        input = { color = field.string{required = true, enum = {"red", "green"}} },
        output = { color = field.string{required = true} },
        function(input)
          return { color = input.color }
        end
      }
      """
    When I run "tactus run --no-sandbox --param color=blue" on the file
    Then the command should fail
    And the command output should contain "color"
    And the command output should contain "Allowed values: red, green"

  Scenario: A value that is not an integer fails and names the field
    Given a Lua DSL file with content:
      """
      Procedure {
        input = { count = field.integer{default = 1} },
        output = { count = field.integer{required = true} },
        function(input)
          return { count = input.count }
        end
      }
      """
    When I run "tactus run --no-sandbox --param count=abc" on the file
    Then the command should fail
    And the command output should contain "Input 'count' expects an integer"

  Scenario: An unknown parameter fails and lists the declared inputs
    Given a Lua DSL file with content:
      """
      Procedure {
        input = { count = field.integer{default = 1} },
        function(input)
          return { count = input.count }
        end
      }
      """
    When I run "tactus run --no-sandbox --param cuont=3" on the file
    Then the command should fail
    And the command output should contain "Unknown input 'cuont'"
    And the command output should contain "Declared inputs: count"

  Scenario: A missing required input prints a short message that shows the --param form
    Given a Lua DSL file with content:
      """
      Procedure {
        input = { name = field.string{required = true} },
        function(input)
          return { name = input.name }
        end
      }
      """
    When I run "tactus run --no-sandbox" on the file
    Then the command should fail
    And the command output should contain "Missing required input 'name'"
    And the command output should contain "--param name="
    And the command output should not contain "Traceback"

  Scenario: Valid parameters are coerced to the declared types
    Given a Lua DSL file with content:
      """
      Procedure {
        input = {
          count = field.integer{default = 1},
          enabled = field.boolean{default = false},
          tags = field.array{}
        },
        output = { summary = field.string{required = true} },
        function(input)
          return { summary = type(input.count) .. ":" .. tostring(input.enabled) .. ":" .. #input.tags }
        end
      }
      """
    When I run "tactus run --no-sandbox --param count=4 --param enabled=yes --param tags=a,b" on the file
    Then the command should succeed
    And the command output should contain "number:true:2"

  Scenario: An output of the wrong type fails the run
    Given a Lua DSL file with content:
      """
      Procedure {
        output = { total = field.integer{required = true} },
        function(input)
          return { total = "many" }
        end
      }
      """
    When I run "tactus run --no-sandbox" on the file
    Then the command should fail
    And the command output should contain "Field 'total' should be integer, got str"
    And the command output should not contain "completed successfully"

  Scenario: An integer output is accepted
    Given a Lua DSL file with content:
      """
      Procedure {
        output = { total = field.integer{required = true} },
        function(input)
          return { total = 3 }
        end
      }
      """
    When I run "tactus run --no-sandbox" on the file
    Then the command should succeed
    And the command output should not contain "Unknown type"

  Scenario: A direct tool call with the wrong argument type is rejected
    Given a Lua DSL file with content:
      """
      add = Tool {
        description = "Add two numbers",
        input = { a = field.number{required = true}, b = field.number{required = true} },
        function(args)
          return args.a + args.b
        end
      }

      Procedure {
        output = { message = field.string{required = true} },
        function(input)
          local ok, err = pcall(function() return add({a = "x", b = 2}) end)
          return { message = tostring(err) }
        end
      }
      """
    When I run "tactus run --no-sandbox" on the file
    Then the command should succeed
    And the command output should contain "Tool 'add' called with invalid input"
    And the command output should contain "Input 'a' expects number"

  Scenario: A Mocks block answers a direct call to a Lua tool
    Given a Lua DSL file with content:
      """
      add = Tool {
        description = "Add two numbers",
        input = { a = field.number{required = true}, b = field.number{required = true} },
        function(args)
          return args.a + args.b
        end
      }

      Mocks {
        add = { returns = 99 }
      }

      Procedure {
        output = { total = field.number{required = true} },
        function(input)
          return { total = add({a = 1, b = 2}) }
        end
      }
      """
    When I run "tactus run --no-sandbox" on the file
    Then the command should succeed
    And the command output should contain "'total': 99"

  Scenario: A mocked agent turn records the mocked tool value
    Given a Lua DSL file with content:
      """
      add = Tool {
        description = "Add one",
        input = { a = field.number{required = true} },
        function(args)
          return args.a + 1
        end
      }

      Mocks {
        add = { returns = { total = 99 } },
        bot = { tool_calls = { { tool = "add", args = { a = 1 } } }, message = "done" }
      }

      bot = Agent { provider = "openai", system_prompt = "Add.", tools = {add} }

      Procedure {
        output = { total = field.number{required = true} },
        function(input)
          bot({message = "go"})
          return { total = add.last_result().total }
        end
      }
      """
    When I run "tactus run --no-sandbox" on the file
    Then the command should succeed
    And the command output should contain "'total': 99"
