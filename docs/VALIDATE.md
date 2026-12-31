# Checking a procedure with `tactus validate`

`tactus validate` reads a `.tac` file and tells you what is wrong with it before you spend a model call finding out. It never runs your procedure and never calls a model, so it is safe to run on every save and in CI.

```bash
tactus validate my_procedure.tac            # full check
tactus validate my_procedure.tac --quick    # syntax only
```

Exit status is `0` when the file is valid and `1` when it has any error. Warnings do not change the exit status.

## What a finding looks like

Each finding names the file, line and column, then shows the line with a caret under the problem:

```
a.tac:1:1: error: Unknown block 'Proceduer'. Did you mean 'Procedure'?
    1 | Proceduer {
      | ^
```

When a close match exists the message ends with "Did you mean ...?". When none exists it says what is allowed instead.

## What it catches

Everything below is valid Lua, so a syntax check alone accepts it. Each one is reported with the line it is on.

### A misspelled block

```lua
Proceduer {
  function(input) return {ok = true} end
}
```

```
a.tac:1:1: error: Unknown block 'Proceduer'. Did you mean 'Procedure'?
```

### A misspelled field type

<!-- listing: invalid because this page demonstrates a validation error -->
```lua
Procedure {
  input = { name = field.strng{required = true} },
  function(input) return {ok = true} end
}
```

```
a.tac:2:26: error: Unknown field type 'field.strng'. Did you mean 'field.string'?
```

The field types are `string`, `number`, `boolean`, `array`, `object` and `integer`. (There is no `field.list`; use `field.array`.)

### An unknown key in a `Procedure` block

<!-- listing: invalid because this page demonstrates a validation error -->
```lua
Procedure {
  inputs = { name = field.string{required = true} },
  function(input) return {ok = true} end
}
```

```
b.tac:2:3: error: Unknown key 'inputs' in Procedure block. Did you mean 'input'?
```

Without this check the misspelled key is silently ignored and the procedure runs with no input schema. The keys a `Procedure` block accepts are `input`, `output`, `state`, `dependencies`, `mode`, `run`, and the reactive keys documented in `docs/REACTIVE_PROCEDURES.md`.

### An undefined name

<!-- listing: invalid because this page demonstrates a validation error -->
```lua
local search_web = Tool { description = "Search", input = {}, function(args) return {} end }
helper = Agent { provider = "openai", model = "gpt-6-luna", system_prompt = "Help",
                 tools = {serch_web} }
Procedure { function(input) return Stat.get("x") end }
```

```
d.tac:2:98: error: Undefined name 'serch_web'. Did you mean 'search_web'?
d.tac:3:36: error: Undefined name 'Stat'. Did you mean 'State'?
```

A name counts as defined when it is a local, a parameter or loop variable, a global assigned anywhere in the file, a Lua standard name, or something Tactus provides (`Agent`, `Tool`, `State`, `Log`, and so on).

### A tool named by string that looks like a typo

```lua
tools = {"search_wbe", search_web}
```

```
d.tac:2:84: warning: Tool 'search_wbe' is not defined in this file. Did you mean 'search_web'?
```

This one is a warning, not an error. A tool named by string can legitimately come from an MCP server or a toolset in your configuration, which the file cannot see, so validate only warns when the name is a near miss of something the file does define.

## What it does not catch

- Mistakes that depend on values at run time (a tool called with the wrong arguments, a missing input).
- Keys inside `Agent`, `Tool` and other blocks other than `Procedure`. Those blocks accept free-form settings.
- Whether a string tool name exists in your configuration. `tactus run` finds that out when the agent starts.

## How it works

Validate parses the file with the Lua grammar and walks the syntax tree. It does not execute the file, because a `.tac` file can contain ordinary Lua that reads files or calls out, and a check must never do that. The cost of that choice is the list above: only mistakes visible in the text are caught.

## What a valid file prints

```
✓ ok.tac is valid
  Declared in this file
  Kind     Names
  Agents   World
```

The table lists what the file declares (procedures, agents, tools, toolsets, inputs, outputs). Kinds with nothing declared are left out; no placeholder values are shown. With `--quick`, validate reports only that the syntax is valid.

See also `tactus doctor` (`docs/DOCTOR.md`) for checking the machine instead of the file.
