# Input and output contracts

A procedure declares what it takes and what it returns. Tactus holds both sides to the declaration: a run that breaks the contract stops with a short message that names the field, and the command exits non-zero.

```lua
Procedure {
  input = {
    color = field.string{required = true, enum = {"red", "green"}},
    count = field.integer{default = 1},
    tags = field.array{},
    enabled = field.boolean{default = false},
  },
  output = {
    total = field.integer{required = true},
  },
  function(input)
    return { total = input.count }
  end
}
```

## Field types

`field.string`, `field.number`, `field.integer`, `field.boolean`, `field.array` and `field.object`. Options: `required`, `default` (ignored when `required = true`), `description`, `enum`.

`field.integer` accepts whole numbers only. A Lua float with no fraction (`3.0`) counts as an integer; `3.5`, booleans and strings do not. `field.number` accepts integers and floats, never booleans.

## Inputs: `tactus run --param name=value`

Each `--param` is turned into the declared type, then every input is checked, **before the first line of the procedure runs**. This is the same for the sandbox and `--no-sandbox`, and `tactus test --param` parses values the same way.

| Declared type | Accepted text | Result |
| --- | --- | --- |
| `string` | anything | kept as written (`007` stays `"007"`) |
| `integer` | `4`, `4.0` | `4` |
| `number` | `4`, `2.5` | `4` or `2.5` |
| `boolean` | `true`, `false`, `yes`, `no`, `y`, `n`, `1`, `0` (any case) | `true` or `false` |
| `array` | JSON (`'[1,2,3]'`) or comma-separated (`a,b,c`) | a list |
| `object` | JSON (`'{"key":"value"}'`) | a table |

Anything else fails. Every problem is reported together, one line per field, and the exit code is 1:

```
$ tactus run report.tac --no-sandbox --param count=abc --param cuont=3 --param enabled=maybe
Error: Invalid inputs for report.tac:
  - Input 'count' expects an integer, got 'abc'
  - Unknown input 'cuont'. Declared inputs: color, count, enabled, tags
  - Input 'enabled' expects a boolean (true or false), got 'maybe'

$ tactus run report.tac --no-sandbox --param color=blue
Error: Invalid inputs for report.tac:
  - Input 'color' has invalid value 'blue'. Allowed values: red, green
```

### Missing required inputs

With no terminal attached (CI, a pipe), a missing required input is one short message that shows the `--param` form to use:

```
$ tactus run report.tac --no-sandbox
Error: Invalid inputs for report.tac:
  - Missing required input 'color' (string). Pass it with --param color=red
```

At a terminal, `tactus run` prompts for the missing values instead, as before. `--interactive` always prompts.

If a procedure declares no inputs at all, `--param` values are passed through (decoded as JSON when they parse, otherwise strings), and names are not checked.

## Outputs

When a procedure returns, the value is checked against `output`. A wrong type, a missing required field or a value outside an `enum` **fails the run**: the exit code is non-zero, no "completed successfully" line is printed, and the error says which field is wrong. This holds for `tactus run` with and without the sandbox, and for `tactus test` (the scenario's "the procedure runs" step fails).

```
$ tactus run report.tac --no-sandbox
✗ Workflow failed

Error: Output validation failed:
  Field 'total' should be integer, got str
```

Fields the procedure returns that are not declared are dropped from the result.

## Tools

A `Tool` declares its arguments with `input`. A direct call from procedure code (`add({a = "x", b = 2})`) is checked against that declaration before the function runs, and a bad call raises an error that names the tool and the argument. `pcall` can catch it.

```
Tool 'add' called with invalid input: Input 'a' expects number, got str ('x')
```

Extra arguments the tool does not declare are passed through.

## Mocks for tools

`Mocks { add = { returns = 99 } }` answers a direct call to a Lua tool (`add({a = 1, b = 2})` gives `99` and the real function does not run), and a mocked agent turn that calls the tool (`tool_calls = {{tool = "add", args = {...}}}`) records the mocked value as the tool's result, so `add.last_result()` returns it. `temporal`, `conditional` and `error` mocks work the same way.

