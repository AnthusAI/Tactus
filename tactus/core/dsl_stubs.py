"""
DSL stub functions for Lua execution.

These functions are injected into the Lua sandbox before executing
.tac files. They populate the registry with declarations.

Current Syntax (assignment-based):
    -- Tools: import from stdlib or define custom
    local done = require("tactus.tools.done")
    multiply = Tool { input = {...}, function(args) ... end }

    -- Agents: assign to variable, tools as variable refs
    greeter = Agent {
        provider = "openai",
        system_prompt = "...",
        tools = {done, multiply}
    }

    -- Procedure: unnamed defaults to "main"
    Procedure {
        output = { result = field.string{required = true} },
        function(input)
            greeter()
            return { result = "done" }
        end
    }

Agent/Tool calls use direct variable access:
    greeter()                       -- Execute agent turn (callable syntax)
    multiply.called()               -- Check if tool was called
    done.last_result()              -- Get last tool result
"""

import dataclasses
import logging
import os
from typing import Any, Callable, Dict, Optional

from jinja2 import Environment, BaseLoader

from .lua_object_boundary import EveryPublicAttributeName
from .registry import RegistryBuilder
from tactus.decisions.decision_handle import TEMPORARY_DECISION_NAME_PREFIX, DecisionHandle
from tactus.primitives.handles import (
    AgentHandle,
    CompactorHandle,
    ContextHandle,
    CorpusHandle,
    ModelHandle,
    ModelLookup,
    RetrieverHandle,
)

logger = logging.getLogger(__name__)


# NEW Builder pattern for field types - moved outside function for import
class FieldDefinition(dict):
    """Special marker class for new field.type{} syntax."""

    pass


def lua_table_to_dict(lua_table: Any) -> Any:
    """
    Convert lupa table to Python dict or list recursively.

    Handles:
    - Nested tables
    - Arrays (tables with numeric indices)
    - Empty tables (converted to empty list)
    - Mixed tables
    - Primitive values
    """
    if lua_table is None:
        return {}

    # Check if it's a lupa table
    if not hasattr(lua_table, "items"):
        # It's a primitive value, return as-is
        return lua_table

    try:
        # Get all keys
        table_keys = list(lua_table.keys())

        # Empty table - return empty list (common for tools = {})
        if not table_keys:
            return []

        # Check if it's an array (all keys are consecutive integers starting from 1)
        if all(isinstance(key, int) for key in table_keys):
            sorted_keys = sorted(table_keys)
            if sorted_keys == list(range(1, len(table_keys) + 1)):
                # It's an array
                return [
                    (
                        lua_table_to_dict(lua_table[key])
                        if hasattr(lua_table[key], "items")
                        else lua_table[key]
                    )
                    for key in sorted_keys
                ]

        # It's a dictionary
        converted_mapping: dict[Any, Any] = {}
        for key, value in lua_table.items():
            # Recursively convert nested tables
            if hasattr(value, "items"):
                converted_mapping[key] = lua_table_to_dict(value)
            else:
                converted_mapping[key] = value
        return converted_mapping

    except (AttributeError, TypeError):
        # Fallback: return as-is
        return lua_table


def _normalize_schema(schema):
    """Convert empty list to empty dict (lua_table_to_dict converts {} to [])."""
    if isinstance(schema, list) and len(schema) == 0:
        return {}
    return schema


def _normalize_handle_name(value: Any) -> Any:
    """Normalize handle references to their names when possible."""
    if hasattr(value, "name"):
        return value.name
    return value


def _normalize_context_pack_entry(entry: Any) -> dict[str, Any]:
    """Normalize Context pack entries into a name-based dict."""
    if isinstance(entry, dict):
        normalized = dict(entry)
        if "name" in normalized:
            normalized["name"] = _normalize_handle_name(normalized["name"])
        return normalized
    return {"name": _normalize_handle_name(entry)}


def _normalize_template_vars(vars_dict: Any) -> Any:
    """Normalize template vars coming from Lua tables."""
    if isinstance(vars_dict, list) and len(vars_dict) == 0:
        return {}
    return vars_dict


def create_dsl_stubs(
    builder: RegistryBuilder,
    tool_primitive: Any = None,
    mock_manager: Any = None,
    runtime_context: Optional[Dict[str, Any]] = None,
) -> dict[str, Callable]:
    """
    Create DSL stub functions that populate the registry.

    These functions are injected into the Lua environment before
    executing the .tac file.

    Args:
        builder: RegistryBuilder to register declarations
        tool_primitive: Optional ToolPrimitive for creating callable ToolHandles
        mock_manager: Optional MockManager for checking module mocks
        runtime_context: Optional runtime context for immediate agent creation
                        (includes registry, mock_manager, execution_context, etc.)

    Returns:
        Dict of DSL functions to inject into Lua, including:
        - Lowercase definition functions: agent, tool, procedure, model
        - Uppercase lookup functions: Agent, Tool, Model
    """
    # Registries for handle lookup
    _agent_registry: dict[str, AgentHandle] = {}
    _tool_registry: dict[str, Any] = {}  # ToolHandle instances
    _model_registry: dict[str, ModelHandle] = {}
    _context_registry: dict[str, ContextHandle] = {}
    _corpus_registry: dict[str, CorpusHandle] = {}
    _retriever_registry: dict[str, RetrieverHandle] = {}
    _compactor_registry: dict[str, CompactorHandle] = {}

    # Store runtime context for immediate agent creation
    _runtime_context = runtime_context or {}

    # Global registry for named procedure stubs to find their implementations
    _procedure_registry = {}

    def _process_procedure_config(
        name: Optional[str], config: Any, procedure_registry: Dict[str, Any]
    ):
        """
        Process procedure config and register the procedure.

        This helper extracts the function from config, registers the procedure,
        and returns a stub for later invocation.

        Args:
            name: Procedure name (defaults to "main" if None)
            config: Lua table with procedure config
            procedure_registry: Registry to store procedure stubs

        Returns:
            NamedProcedureStub for the registered procedure
        """
        # Default to "main" if no name provided (for assignment-based syntax)
        if name is None:
            name = "main"
        # Extract the function from the raw Lua table before conversion
        # In Lua tables, unnamed elements are stored with numeric indices (1-based)
        run_function = None

        # Check for function in array part of table (numeric indices)
        if hasattr(config, "__getitem__"):
            # Try to get function from numeric indices (Lua uses 1-based indexing)
            for index in range(1, 10):  # Check first few positions
                try:
                    candidate_item = config[index]
                    if callable(candidate_item):
                        run_function = candidate_item
                        # Remove from table so it doesn't appear in config_dict
                        config[index] = None
                        break
                except (KeyError, TypeError):
                    break

        # Now convert to dict (excluding the function we removed)
        config_dict = lua_table_to_dict(config)
        # Normalize empty config (lua {} -> python [])
        if isinstance(config_dict, list) and len(config_dict) == 0:
            config_dict = {}

        # If we got a list with None values from removing function, clean it up
        if isinstance(config_dict, list):
            config_dict = [x for x in config_dict if x is not None]
            if len(config_dict) == 0:
                config_dict = {}
            else:
                # Ignore extra positional entries that cannot be mapped to config fields.
                config_dict = {}

        # If no function found in array part, check for legacy 'run' field
        if run_function is None:
            run_function = config_dict.pop("run", None)

        procedure_mode = config_dict.get("mode")
        if procedure_mode is not None:
            if name != "main":
                raise TypeError(f"Procedure '{name}': mode is only supported on the main Procedure")
            builder.register_procedure_mode(procedure_mode)

        if run_function is None and procedure_mode != "reactive":
            raise TypeError(
                f"Procedure '{name}' requires a function. "
                f"Use: Procedure {{ input = {{...}}, function() ... end }}"
            )

        # Extract schemas (normalize empty lists to dicts)
        input_schema = _normalize_schema(config_dict.get("input", {}))
        output_schema = _normalize_schema(config_dict.get("output", {}))
        state_schema = _normalize_schema(config_dict.get("state", {}))

        # Also extract dependencies schema if present
        dependencies_schema = _normalize_schema(config_dict.get("dependencies", {}))

        # Register named procedure (pass dependencies as part of state for now)
        # Future: Add dedicated dependencies field to registry
        if dependencies_schema:
            state_schema["_dependencies"] = dependencies_schema

        builder.register_named_procedure(
            name, run_function, input_schema, output_schema, state_schema
        )

        # Return a stub that will delegate to the registry at call time
        class NamedProcedureStub:
            """
            Stub that delegates to the actual ProcedureCallable when called.
            This gets replaced during runtime initialization.
            """

            lua_readable_attribute_names = frozenset()

            def __init__(self, proc_name, registry):
                self.name = proc_name
                self.registry = registry

            def __call__(self, *args):
                # Look up the real implementation from the registry
                if self.name in self.registry:
                    return self.registry[self.name](*args)
                else:
                    raise RuntimeError(f"Named procedure '{self.name}' not initialized yet")

        stub = NamedProcedureStub(name, procedure_registry)
        procedure_registry[name] = stub  # Store stub temporarily
        return stub

    def _procedure(name_or_config=None, config=None, run_fn=None):
        """
        Procedure definition supporting multiple syntax variants.

        Unnamed syntax (becomes the main entry point):
            Procedure {
                input = {...},
                output = {...},
                function(input) ... end
            }
            -- This automatically becomes "main" procedure

        Named procedure syntax:
            main = Procedure {
                input = {...},
                output = {...},
                function(input)
                    return {result = input.value * 2}
                end
            }

        Sub-procedure syntax:
            helper = Procedure {
                input = {...},
                output = {...},
                function(input)
                    return {result = input.value * 2}
                end
            }

        Note: Only ONE unnamed Procedure is allowed per file.
        Multiple unnamed Procedures will result in a validation error.

        Args:
            name_or_config: Must be None (assignment-based syntax)
            config: Procedure configuration table
            run_fn: Not used (kept for compatibility)

        Returns:
            ProcedureStub that will be registered when assigned to a variable
        """
        # Check if this is assignment-based syntax: main = Procedure { ... }
        # In this case, name_or_config is the table/config
        if name_or_config is not None and hasattr(name_or_config, "items"):
            # This is: variable = Procedure { ... }
            # We can't know the variable name here, so return a callable stub
            # that will process the config when assigned
            config_table = name_or_config
            return _process_procedure_config(None, config_table, _procedure_registry)

        # First argument must be a string name for curried syntax
        name = name_or_config
        if name is not None and not isinstance(name, str):
            raise TypeError(
                f"Procedure() first argument must be a string name, got {type(name).__name__}"
            )

        # Check if this is old-style 3-argument call
        if config is not None or run_fn is not None:
            # Old syntax: procedure("name", {config}, function)
            # Convert config if needed
            if config is not None:
                config_dict = lua_table_to_dict(config)
            else:
                config_dict = {}

            # Normalize empty config (lua {} -> python [])
            if isinstance(config_dict, list) and len(config_dict) == 0:
                config_dict = {}

            if run_fn is None:
                raise TypeError(
                    f"procedure '{name}' requires a function in old syntax. "
                    f"Use: procedure('{name}', {{config}}, function() ... end)"
                )

            # Extract schemas (normalize empty lists to dicts)
            input_schema = _normalize_schema(config_dict.get("input", {}))
            output_schema = _normalize_schema(config_dict.get("output", {}))
            state_schema = _normalize_schema(config_dict.get("state", {}))

            # Register named procedure
            builder.register_named_procedure(
                name, run_fn, input_schema, output_schema, state_schema
            )

            # Return a stub that will delegate to the registry at call time
            class NamedProcedureStub:
                """
                Stub that delegates to the actual ProcedureCallable when called.
                This gets replaced during runtime initialization.
                """

                lua_readable_attribute_names = frozenset()

                def __init__(self, proc_name, registry):
                    self.name = proc_name
                    self.registry = registry

                def __call__(self, *args):
                    # Look up the real implementation from the registry
                    if self.name in self.registry:
                        return self.registry[self.name](*args)
                    else:
                        raise RuntimeError(f"Named procedure '{self.name}' not initialized yet")

            stub = NamedProcedureStub(name, _procedure_registry)
            _procedure_registry[name] = stub  # Store stub temporarily
            return stub

        if name is not None:

            def _curried(config_table=None):
                if config_table is None or not hasattr(config_table, "items"):
                    raise TypeError(
                        f"procedure '{name}' requires a configuration table. "
                        'Use: Procedure "name" { ... } or name = Procedure { ... }.'
                    )
                return _process_procedure_config(name, config_table, _procedure_registry)

            return _curried

        return None

    _reactive_lua_binding = _runtime_context.get("reactive_lua_binding")

    def _declare_inbox(inbox_config=None):
        if inbox_config is None or not hasattr(inbox_config, "items"):
            raise TypeError("Inbox requires a configuration table: Inbox { sources = {...} }")
        inbox_settings = lua_table_to_dict(inbox_config)
        if isinstance(inbox_settings, list):
            inbox_settings = {}
        sources = inbox_settings.get("sources")
        if isinstance(sources, dict):
            sources = list(sources.values())
        inbox_settings["sources"] = sources
        builder.register_reactive_inbox(inbox_settings)

    class InboxNamespace:
        """Inbox { ... } declares the inbox; Inbox.archived({since = ...}) reads the archive."""

        lua_readable_attribute_names = frozenset({"archived"})

        def __call__(self, inbox_config=None):
            return _declare_inbox(inbox_config)

        def archived(self, query=None):
            since = None
            source = None
            if query is not None and hasattr(query, "items"):
                since = query["since"]
                source = query["source"]
            if _reactive_lua_binding is None:
                raise RuntimeError("Inbox.archived is only available in a reactive procedure")
            return _reactive_lua_binding.archived_events_for_lua(since, source)

    def _declare_outbox(outbox_config=None):
        if outbox_config is None or not hasattr(outbox_config, "items"):
            raise TypeError("Outbox requires a configuration table: Outbox { channels = {...} }")
        outbox_settings = lua_table_to_dict(outbox_config)
        if isinstance(outbox_settings, list):
            outbox_settings = {}
        channels = outbox_settings.get("channels")
        if isinstance(channels, list):
            channels = {}
        outbox_settings["channels"] = channels
        builder.register_reactive_outbox(outbox_settings)

    class OutboxNamespace:
        """Outbox { channels = ... } declares channels; Outbox.send { ... } queues a message."""

        lua_readable_attribute_names = frozenset({"send"})

        def __call__(self, outbox_config=None):
            return _declare_outbox(outbox_config)

        def send(self, message=None):
            if message is None or not hasattr(message, "items"):
                raise TypeError("Outbox.send requires a table: Outbox.send { channel = ... }")
            if _reactive_lua_binding is None:
                raise RuntimeError("Outbox.send is only available in a reactive procedure")
            return _reactive_lua_binding.send_outbound_message(lua_table_to_dict(message))

    from tactus.reactive.rule_matchers import FieldRef, matcher_stub_functions

    _rule_condition_factories: list = []

    def _rule_condition_factory():
        if not _rule_condition_factories:
            from tactus.reactive.rule_conditions import RuleConditionFactory

            _rule_condition_factories.append(RuleConditionFactory(_runtime_context["sandbox"]))
        return _rule_condition_factories[0]

    class ReactiveRuleNamespace:
        """The On namespace: On.event "name" { source = ..., when = ..., handle = ... }."""

        lua_readable_attribute_names = frozenset({"event", "timer", "silence"})

        def event(self, rule_name=None):
            if not isinstance(rule_name, str) or not rule_name:
                raise TypeError('On.event requires a rule name: On.event "name" { ... }')

            def register_event_rule(rule_config=None):
                if rule_config is None or not hasattr(rule_config, "items"):
                    raise TypeError(f'On.event "{rule_name}" requires a configuration table')
                rule_source = rule_config["source"]
                rule_handler = rule_config["handle"]
                rule_condition = rule_config["when"]
                if not isinstance(rule_source, str):
                    raise TypeError(f'On.event "{rule_name}" requires a string source')
                if not callable(rule_handler):
                    raise TypeError(f'On.event "{rule_name}" requires a handle function')
                condition_callable, condition_kind = _rule_condition_factory().build_condition(
                    rule_name, rule_condition
                )
                builder.register_reactive_event_rule(
                    {
                        "name": rule_name,
                        "source": rule_source,
                        "when": condition_callable,
                        "handle": rule_handler,
                        "condition_kind": condition_kind,
                        "matcher": getattr(condition_callable, "matcher", None),
                    }
                )

            return register_event_rule

        def timer(self, rule_name=None):
            if not isinstance(rule_name, str) or not rule_name:
                raise TypeError('On.timer requires a rule name: On.timer "name" { ... }')

            def register_timer_rule(rule_config=None):
                if rule_config is None or not hasattr(rule_config, "items"):
                    raise TypeError(f'On.timer "{rule_name}" requires a configuration table')
                rule_handler = rule_config["handle"]
                if not callable(rule_handler):
                    raise TypeError(f'On.timer "{rule_name}" requires a handle function')
                builder.register_reactive_timer_rule(
                    {
                        "name": rule_name,
                        "configuration": {
                            field_name: rule_config[field_name]
                            for field_name in ("every", "at", "timezone")
                            if rule_config[field_name] is not None
                        },
                        "handle": rule_handler,
                    }
                )

            return register_timer_rule

        def silence(self, rule_name=None):
            if not isinstance(rule_name, str) or not rule_name:
                raise TypeError('On.silence requires a rule name: On.silence "name" { ... }')

            def register_silence_rule(rule_config=None):
                if rule_config is None or not hasattr(rule_config, "items"):
                    raise TypeError(f'On.silence "{rule_name}" requires a configuration table')
                rule_handler = rule_config["handle"]
                rule_condition = rule_config["when"]
                if not callable(rule_handler):
                    raise TypeError(f'On.silence "{rule_name}" requires a handle function')
                if rule_condition is not None and not callable(rule_condition):
                    raise TypeError(
                        f'On.silence "{rule_name}": a Lua boolean was passed where a matcher or '
                        "function is expected. Use when = function(event) ... end."
                    )
                builder.register_reactive_silence_rule(
                    {
                        "name": rule_name,
                        "source": rule_config["source"],
                        "after": rule_config["after"],
                        "when": rule_condition,
                        "handle": rule_handler,
                    }
                )

            return register_silence_rule

    def _task(name_or_config=None, config=None):
        """
        Task declaration stub.

        Supports:
          Task "name" { ... }
          name = Task { ... }  (name not available at runtime)
        """
        # Task "name" { ... }
        if isinstance(name_or_config, str):
            task_name = name_or_config
            if config is None:

                def _curried(task_config=None):
                    if task_config is None or not hasattr(task_config, "items"):
                        raise TypeError(
                            f"Task '{task_name}' requires a configuration table. "
                            'Use: Task "name" { ... } or name = Task { ... }.'
                        )
                    return _task(task_name, task_config)

                return _curried
            task_config = config or {}
            if hasattr(task_config, "__setitem__"):
                try:
                    task_config["__task_name"] = task_name
                    task_config["__tactus_task_config"] = True
                except Exception as exc:
                    logger.debug("Failed to set task metadata markers for '%s': %s", task_name, exc)
            task_config_dict = lua_table_to_dict(task_config)
            if "entry" in task_config_dict and not callable(task_config_dict["entry"]):
                raise TypeError(f"Task '{task_name}' entry must be a function")
            builder.register_task(task_name, task_config_dict)

            if hasattr(task_config, "items"):
                for key, value in task_config.items():
                    child_name = None
                    if isinstance(key, str):
                        child_name = key
                    if not hasattr(value, "items"):
                        continue
                    child_config = lua_table_to_dict(value)
                    if not child_name and isinstance(child_config, dict):
                        child_name = child_config.get("__task_name")
                    if child_name and isinstance(child_config, dict) and "entry" in child_config:
                        builder.register_task(child_name, child_config, parent=task_name)
            return task_config

        # Assignment-based: name = Task { ... }
        if name_or_config is not None and hasattr(name_or_config, "items"):
            task_config = name_or_config
            if hasattr(task_config, "__setitem__"):
                try:
                    task_config["__tactus_task_config"] = True
                except Exception as exc:
                    logger.debug("Failed to set assignment task metadata marker: %s", exc)
            if hasattr(task_config, "items"):
                child_tasks = {}
                for key, value in task_config.items():
                    if not (isinstance(key, str) and hasattr(value, "items")):
                        continue
                    try:
                        marker = value["__tactus_task_config"]
                    except Exception as exc:
                        logger.debug("Failed reading task marker for child '%s': %s", key, exc)
                        marker = False
                    if marker:
                        child_tasks[key] = value
                if child_tasks:
                    try:
                        task_config["__tactus_child_tasks"] = child_tasks
                    except Exception as exc:
                        logger.debug("Failed storing child task metadata: %s", exc)
            return task_config

        return {}

    def _include_tasks(path=None, namespace=None):
        """IncludeTasks stub (records include for runtime)."""
        if hasattr(path, "items"):
            include_config = lua_table_to_dict(path)
            include_path = include_config.get("path")
            include_namespace = include_config.get("namespace")
            if isinstance(include_path, str):
                builder.register_include_tasks(include_path, include_namespace)
            return None
        if isinstance(path, str):
            builder.register_include_tasks(path, namespace if isinstance(namespace, str) else None)
        return None

    def _prompt(prompt_name: str, content: str) -> None:
        """Register a prompt template."""
        builder.register_prompt(prompt_name, content)

    def _toolset(toolset_name: str, config=None):
        """
        Toolset definition supporting both old and new syntax.

        Old syntax (deprecated):
            Toolset("name", {config})

        New syntax (curried):
            Toolset "name" { config }

        Supports multiple sources:
        - Import all tools from a .tac file via use = "./helpers/math.tac"
        - MCP server collection via use = "mcp.filesystem"
        - Group existing tools via tools = ["tool1", "tool2"]

        Args:
            toolset_name: Name of the toolset
            config: Optional config dict (for old syntax)

        Returns:
            Function that accepts config (new syntax) or None (old syntax)

        Example (Import from file):
            Toolset "math" { use = "./helpers/math.tac" }

        Example (MCP server):
            Toolset "filesystem" {
                use = "mcp.filesystem",
                include = {"read_file", "write_file"},  -- optional filter
                exclude = {"delete_file"}               -- optional filter
            }

        Example (Group existing tools):
            Toolset "research" {
                tools = {"search", "analyze", "summarize"}
            }

        Example (Inline Lua tools):
            Toolset "custom" {
                tools = {
                    {
                        name = "my_tool",
                        description = "A custom tool",
                        input = {text = field.string{required = true}},
                        function(args) return args.text:upper() end
                    }
                }
            }
        """
        # Check if this is old-style 2-argument call
        if config is not None:
            # Old syntax: Toolset("name", {config})
            config_dict = lua_table_to_dict(config)

            # Normalize empty config
            if isinstance(config_dict, list) and len(config_dict) == 0:
                config_dict = {}

            # Register the toolset
            builder.register_toolset(toolset_name, config_dict)
            return None

        # New curried syntax - return a function that accepts config
        def accept_config(config):
            """Accept config and register toolset."""
            config_dict = lua_table_to_dict(config)

            # Normalize empty config
            if isinstance(config_dict, list) and len(config_dict) == 0:
                config_dict = {}

            # Register the toolset
            builder.register_toolset(toolset_name, config_dict)

        return accept_config

    def _hitl(hitl_name: str, config) -> None:
        """Register a HITL interaction point."""
        builder.register_hitl(hitl_name, lua_table_to_dict(config))

    def _model(model_name: str):
        """
        Curried model definition: model "name" { config }

        First call captures name, returns config acceptor.

        Args:
            model_name: Model name (string identifier)

        Returns:
            Function that accepts config and returns ModelHandle

        Example (Lua):
            Model "classifier" {
                type = "pytorch",
                path = "models/classifier.pt",
                input = { text = "string" },
                output = { label = "string" }
            }

            local result = Model("classifier")({text = "hello"})
            local out = result.output or result
        """

        def accept_config(config) -> ModelHandle:
            """Accept config and register model."""
            config_dict = lua_table_to_dict(config)
            builder.register_model(model_name, config_dict)

            # Create and register handle for lookup
            handle = ModelHandle(model_name)
            _model_registry[model_name] = handle

            # If this model is being defined during procedure execution (not during the
            # initial parse/registration pass), connect it immediately so it can be
            # called right away (stdlib helpers often construct models dynamically).
            if _runtime_context and not _runtime_context.get("is_parsing", False):
                try:
                    from tactus.primitives.model import ModelPrimitive

                    primitive = ModelPrimitive(
                        model_name=model_name,
                        config=config_dict,
                        context=_runtime_context.get("execution_context"),
                        mock_manager=_runtime_context.get("mock_manager"),
                        reasoning_effort=_runtime_context.get("reasoning_effort"),
                        verbosity=_runtime_context.get("verbosity"),
                        max_tokens=_runtime_context.get("max_tokens"),
                        temperature=_runtime_context.get("temperature"),
                    )
                    handle._set_primitive(primitive)
                    _runtime_context.setdefault("_created_models", {})[model_name] = primitive
                except Exception:
                    # Fallback to two-phase initialization; runtime will enhance handles later.
                    pass
            return handle

        return accept_config

    def _question_builder(question_type: str):
        def build_question(builder_options=None):
            from tactus.decisions.question_definitions import (
                question_definition_from_builder_options,
            )

            if hasattr(builder_options, "items"):
                builder_options = lua_table_to_dict(builder_options)
            return question_definition_from_builder_options(question_type, builder_options)

        return build_question

    question = {
        "yes_no": _question_builder("yes_no"),
        "choice": _question_builder("choice"),
        "score": _question_builder("score"),
        "box": _question_builder("box"),
    }

    def _decision_primitive_named(decision_name: str):
        from tactus.decisions.decision_primitive import DecisionPrimitive

        created_decisions = (
            _runtime_context.setdefault("_created_decisions", {})
            if _runtime_context is not None
            else {}
        )
        if decision_name not in created_decisions:
            created_decisions[decision_name] = DecisionPrimitive(
                builder.registry.decisions[decision_name],
                execution_context=(_runtime_context or {}).get("execution_context"),
                mock_manager=(_runtime_context or {}).get("mock_manager") or mock_manager,
                log_handler=(_runtime_context or {}).get("log_handler"),
                resolve_template=(_runtime_context or {}).get("resolve_decision_template"),
                answers_given_by_the_scenario=lambda: (
                    (_runtime_context or {})
                    .get("decision_answers_given_by_the_scenario", {})
                    .get(decision_name, {})
                ),
            )
        return created_decisions[decision_name]

    def _register_decision(decision_name: str, configuration: Any):
        from tactus.decisions.decision_declaration import (
            decision_declaration_from_configuration,
        )
        from tactus.decisions.decision_handle import (
            TEMPORARY_DECISION_NAME_PREFIX,
            DecisionHandle,
        )
        from tactus.decisions.question_definitions import DecisionDeclarationError

        configuration_dict = lua_table_to_dict(configuration)
        if not isinstance(configuration_dict, dict):
            configuration_dict = {}
        declared_name = configuration_dict.get("name")
        if isinstance(declared_name, str) and declared_name:
            decision_name = declared_name
        try:
            decision_declaration = decision_declaration_from_configuration(
                decision_name,
                configuration_dict,
                default_provider=os.environ.get("DEFAULT_DECISION_PROVIDER"),
                default_model=os.environ.get("DEFAULT_DECISION_MODEL"),
            )
        except DecisionDeclarationError as declaration_error:
            if decision_name.startswith(TEMPORARY_DECISION_NAME_PREFIX):
                raise DecisionDeclarationError(
                    str(declaration_error).replace(f"Decision '{decision_name}'", "Decision")
                ) from None
            raise
        for declaration_warning in decision_declaration.warnings:
            logger.warning(declaration_warning)
        builder.register_decision(decision_name, decision_declaration)
        return DecisionHandle(decision_name, _decision_primitive_named, lua_table_to_dict)

    def _new_decision(name_or_configuration=None):
        """
        Decision factory for assignment-based and curried syntax.

            triage = Decision { provider = "typesafe", model = "jev-1.14.0", questions = { ... } }
            Decision "triage" { ... }
        """
        import uuid

        from tactus.decisions.decision_handle import (
            TEMPORARY_DECISION_NAME_PREFIX,
            DecisionHandle,
        )

        if isinstance(name_or_configuration, str):
            decision_name = name_or_configuration
            if decision_name in builder.registry.decisions:
                return DecisionHandle(decision_name, _decision_primitive_named, lua_table_to_dict)

            def accept_configuration(configuration):
                return _register_decision(decision_name, configuration)

            return accept_configuration

        if name_or_configuration is None:
            raise TypeError("Decision requires a configuration table")
        return _register_decision(
            f"{TEMPORARY_DECISION_NAME_PREFIX}{uuid.uuid4().hex[:8]}", name_or_configuration
        )

    def _template(template_text: str, vars_table: Any = None) -> dict[str, Any]:
        """
        Create a template directive for context messages.

        Args:
            template_text: Template string with {input.*} or {context.*} markers
            vars_table: Optional vars table for template values

        Returns:
            Dict describing the template directive
        """
        if not isinstance(template_text, str):
            raise TypeError("template() expects a string")
        vars_dict = lua_table_to_dict(vars_table) if vars_table is not None else {}
        vars_dict = _normalize_template_vars(vars_dict)
        return {"template": template_text, "vars": vars_dict}

    def _message_from_arg(message_type: str, arg: Any) -> dict[str, Any]:
        """Create a message directive from a literal or template directive."""
        if isinstance(arg, dict) and "template" in arg:
            return {
                "type": message_type,
                "template": arg.get("template"),
                "vars": arg.get("vars", {}),
            }
        if isinstance(arg, str):
            return {"type": message_type, "content": arg}
        raise TypeError(f"{message_type}() expects a string or template(...) directive")

    def _system(arg: Any) -> dict[str, Any]:
        """System message directive for Context messages."""
        return _message_from_arg("system", arg)

    def _user(arg: Any) -> dict[str, Any]:
        """User message directive for Context messages."""
        return _message_from_arg("user", arg)

    def _assistant(arg: Any) -> dict[str, Any]:
        """Assistant message directive for Context messages."""
        return _message_from_arg("assistant", arg)

    def _context_insert(pack: Any, budget: Any = None) -> dict[str, Any]:
        """Context pack insertion directive for Context messages."""
        if hasattr(pack, "name"):
            pack_name = pack.name
        else:
            pack_name = pack
        if not isinstance(pack_name, str):
            raise TypeError("context() expects a context or retriever reference")
        budget_dict = lua_table_to_dict(budget) if budget is not None else None
        if isinstance(budget_dict, list) and len(budget_dict) == 0:
            budget_dict = None
        directive = {"type": "context", "name": pack_name}
        if budget_dict is not None:
            directive["budget"] = budget_dict
        return directive

    def _context_history() -> dict[str, Any]:
        """History insertion directive for Context messages."""
        return {"type": "history"}

    def _specification(*args) -> None:
        """Register BDD specs.

        Supported forms:
          - Specification([[ Gherkin text ]])    (inline Gherkin)
          - Specification("name", { ... })       (structured form; legacy)
          - Specification { from = "path" }      (external file reference)
        """
        if len(args) == 1:
            single_argument = args[0]
            # Check if it's a table with 'from' parameter
            if isinstance(single_argument, dict) or (
                hasattr(single_argument, "keys") and callable(single_argument.keys)
            ):
                config = (
                    lua_table_to_dict(single_argument)
                    if not isinstance(single_argument, dict)
                    else single_argument
                )
                if "from" in config:
                    builder.register_specs_from(config["from"])
                    return
            # Otherwise treat as inline Gherkin text
            builder.register_specifications(single_argument)
            return
        if len(args) >= 2:
            spec_name, scenarios = args[0], args[1]
            builder.register_specification(spec_name, lua_table_to_dict(scenarios))
            return
        raise TypeError("Specification expects gherkin_text, {from='path'}, or (name, scenarios)")

    def _policy(policy_source: Any = None) -> None:
        if policy_source is not None and not isinstance(policy_source, str):
            policy_source = lua_table_to_dict(policy_source)
        builder.register_policy(policy_source)

    def _specifications(gherkin_text: str) -> None:
        """Register Gherkin BDD specifications."""
        builder.register_specifications(gherkin_text)

    def _step(step_text: str, lua_function) -> None:
        """Register a custom step definition."""
        builder.register_custom_step(step_text, lua_function)

    def _evaluation(config) -> None:
        """Register evaluation configuration.

        Supported forms:
          - Evaluation({ runs=..., parallel=... })          (single-run config)
          - Evaluation({ dataset=..., evaluators=..., ...}) (alias for Evaluations)
        """
        config_dict = lua_table_to_dict(config or {})
        evaluation_keys = ("dataset", "dataset_file", "evaluators", "thresholds")
        if any(key in config_dict for key in evaluation_keys):
            builder.register_evaluations(config_dict)
            return
        builder.set_evaluation_config(config_dict)

    def _evaluations(config) -> None:
        """Register Pydantic Evals evaluation configuration."""
        builder.register_evaluations(lua_table_to_dict(config or {}))

    def _default_provider(provider: str) -> None:
        """Set default provider."""
        builder.set_default_provider(provider)

    def _default_model(model: str) -> None:
        """Set default model."""
        builder.set_default_model(model)

    def _return_prompt(prompt: str) -> None:
        """Set return prompt."""
        builder.set_return_prompt(prompt)

    def _error_prompt(prompt: str) -> None:
        """Set error prompt."""
        builder.set_error_prompt(prompt)

    def _status_prompt(prompt: str) -> None:
        """Set status prompt."""
        builder.set_status_prompt(prompt)

    def _async(enabled: bool) -> None:
        """Set async execution flag."""
        builder.set_async(enabled)

    def _max_depth(depth: int) -> None:
        """Set maximum recursion depth."""
        builder.set_max_depth(depth)

    def _max_turns(turns: int) -> None:
        """Set maximum turns."""
        builder.set_max_turns(turns)

    # Built-in session filters
    def _last_n(n: int) -> tuple:
        """Filter to keep last N messages."""
        return ("last_n", n)

    def _first_n(n: int) -> tuple:
        """Filter to keep first N messages."""
        return ("first_n", n)

    def _token_budget(max_tokens: int) -> tuple:
        """Filter by token budget."""
        return ("token_budget", max_tokens)

    def _head_tokens(max_tokens: int) -> tuple:
        """Filter to keep earliest messages within token budget."""
        return ("head_tokens", max_tokens)

    def _tail_tokens(max_tokens: int) -> tuple:
        """Filter to keep latest messages within token budget."""
        return ("tail_tokens", max_tokens)

    def _by_role(role: str) -> tuple:
        """Filter by message role."""
        return ("by_role", role)

    def _system_prefix() -> tuple:
        """Filter to keep leading system messages."""
        return ("system_prefix", None)

    def _compose(*filters) -> tuple:
        """Compose multiple filters."""
        return ("compose", filters)

    # Built-in spec matchers
    def _contains(value: Any) -> tuple:
        """Matcher: contains value."""
        return ("contains", value)

    def _equals(value: Any, *event_rule_arguments: Any) -> Any:
        """Spec matcher equals(value); with a value to compare, the event rule matcher."""
        if event_rule_arguments:
            from tactus.reactive.rule_matchers import build_leaf_matcher

            return build_leaf_matcher("equals", value, *event_rule_arguments)
        return ("equals", value)

    def _matches(pattern: str) -> tuple:
        """Matcher: matches regex pattern."""
        return ("matches", pattern)

    def _input(schema) -> None:
        """
        Top-level input schema declaration for script mode.

        Used when there's no explicit main procedure - defines input
        for the top-level script code.

        Example:
            input {
                query = {type = "string", required = true},
                limit = {type = "number", default = 10}
            }
        """
        schema_dict = lua_table_to_dict(schema)
        builder.register_top_level_input(schema_dict)

    def _output(schema) -> None:
        """
        Top-level output schema declaration for script mode.

        Used when there's no explicit main procedure - defines output
        for the top-level script code.

        Example:
            output {
                result = {type = "string", required = true},
                count = {type = "number", required = true}
            }
        """
        schema_dict = lua_table_to_dict(schema)
        builder.register_top_level_output(schema_dict)

    # NEW Builder pattern for field types
    def _field_builder(field_type: str):
        """Create a field builder for the given type."""

        def build_field(options=None):
            """Build a field with the given options."""
            if options is None:
                options = {}

            # Convert Lua table to dict if needed
            if hasattr(options, "items"):
                options = lua_table_to_dict(options)
            if isinstance(options, list) and len(options) == 0:
                options = {}

            # Create a FieldDefinition (subclass of dict) to mark new syntax
            result = FieldDefinition()
            result["type"] = field_type

            # Add required flag (default to false)
            result["required"] = options.get("required", False)

            # Add default value if provided and not required
            if "default" in options and not result["required"]:
                result["default"] = options["default"]

            # Add description if provided
            if "description" in options:
                result["description"] = options["description"]

            return result

        return build_field

    # Create the field table with builders for each type
    field = {
        "string": _field_builder("string"),
        "number": _field_builder("number"),
        "boolean": _field_builder("boolean"),
        "array": _field_builder("array"),
        "object": _field_builder("object"),
        "integer": _field_builder("integer"),
    }

    def _evaluator_builder(evaluator_type: str):
        """Create a simple evaluator config builder for Evaluation(s)({ evaluators = {...} })."""

        def build_evaluator(options=None):
            if options is None:
                options = {}
            if hasattr(options, "items"):
                options = lua_table_to_dict(options)
            if not isinstance(options, dict):
                options = {}
            evaluator_config = {"type": evaluator_type}
            evaluator_config.update(options)
            return evaluator_config

        return build_evaluator

    # Evaluation(s)() helper constructors (Pydantic Evals integration).
    # These are configuration builders, not runtime behavior.
    field["equals_expected"] = _evaluator_builder("equals_expected")
    field["min_length"] = _evaluator_builder("min_length")
    field["contains"] = _evaluator_builder("contains")

    # Create lookup functions for uppercase names (Agent, Model)
    # These allow: Agent("greeter")(), Model("classifier")()  (callable syntax)
    _Model = ModelLookup(_model_registry)

    # For Tool lookup, we'll add __call__ to ToolPrimitive
    # Set the tool registry on the primitive so it can do lookups
    if tool_primitive is not None:
        tool_primitive.set_tool_registry(_tool_registry)

    # Create hybrid functions that handle both definition and lookup
    class HybridModel:
        """Callable that handles both Model definition and lookup."""

        lua_readable_attribute_names = frozenset()

        def __init__(self, definer, lookup):
            self.definer = definer
            self.lookup = lookup

        def __call__(self, name, config=None):
            try:
                # NEW: Assignment syntax - Model {config} with no name
                # When called as: my_model = Model {type = "http", ...}
                # Lua passes the config table (not a string, not None)
                if not isinstance(name, str) and config is None:
                    # Assignment syntax: generate temp name and register
                    import uuid

                    temporary_name = f"_temp_model_{uuid.uuid4().hex[:8]}"
                    config_dict = lua_table_to_dict(name)
                    builder.register_model(temporary_name, config_dict)

                    handle = ModelHandle(temporary_name)
                    _model_registry[temporary_name] = handle
                    return handle

                # If config is provided, it's old-style definition: Model("name", {config})
                if config is not None:
                    return self.definer(name, config)

                # If called with just a string
                if isinstance(name, str):
                    # Check if the model is already defined (lookup case)
                    try:
                        if self.lookup and name in self.lookup._registry:
                            # This is a lookup: Model("name") where model exists
                            return self.lookup(name)
                    except (TypeError, KeyError) as exc:
                        logger.debug("Model lookup probe failed for '%s': %s", name, exc)
                    # This is the start of a definition: Model "name" {...}
                    # Return the curried function from definer
                    return self.definer(name)

                # Otherwise pass through to definer
                return self.definer(name, config)  # pragma: no cover
            except TypeError as error:
                # Handle unhashable type errors from Lua tables
                if "unhashable type" in str(error):
                    # This is assignment syntax with a Lua table
                    import uuid

                    temporary_name = f"_temp_model_{uuid.uuid4().hex[:8]}"
                    config_dict = lua_table_to_dict(name)
                    builder.register_model(temporary_name, config_dict)

                    handle = ModelHandle(temporary_name)
                    _model_registry[temporary_name] = handle
                    return handle
                raise

    def _signature(sig_input, config=None):
        """
        Create a DSPy Signature.

        Supports both string format and structured format.

        String format:
        - Simple: "question -> answer"
        - Multi-field: "context, question -> reasoning, answer"
        - Typed: "question: str -> answer: str"

        Structured format (curried):
        - Signature "name" { input = {...}, output = {...} }

        Args:
            sig_input: Signature string like "question -> answer" or name for curried form
            config: Optional config dict (for structured form)

        Returns:
            A dspy.Signature class

        Example (Lua):
            -- String form
            Signature("question -> answer")
            Signature("context, question -> reasoning, answer")

            -- Structured form
            Signature "qa" {
                input = {
                    question = field.string{description = "The question to answer"}
                },
                output = {
                    answer = field.string{description = "The answer"}
                }
            }
        """
        from tactus.dspy import create_signature

        # String form - check if it looks like a signature string (contains "->")
        if isinstance(sig_input, str):
            if "->" in sig_input:
                # This is a signature string like "question -> answer"
                return create_signature(sig_input)
            else:
                # This is a name for curried form: Signature "name" {...}
                def accept_config(config):
                    """Accept config and create structured signature."""
                    config_dict = lua_table_to_dict(config)

                    # Normalize empty config
                    if isinstance(config_dict, list) and len(config_dict) == 0:
                        config_dict = {}

                    return create_signature(config_dict, name=sig_input)

                return accept_config

        # Direct dict form: Signature({ input = {...}, output = {...} })
        if hasattr(sig_input, "items"):
            config_dict = lua_table_to_dict(sig_input)
            return create_signature(config_dict)

        raise TypeError(
            f"Signature expects a string like 'input -> output' or a name for structured form, "
            f"got {type(sig_input).__name__}"
        )

    def _lm(model: str, config=None):
        """
        Configure Language Model for DSPy operations.

        Uses LiteLLM's model naming convention:
        - OpenAI: "openai/gpt-6-luna", "openai/gpt-6-luna"
        - Anthropic: "anthropic/claude-3-5-sonnet-20241022"
        - AWS Bedrock: "bedrock/anthropic.claude-3-5-sonnet-20240620-v1:0"
        - Google: "gemini/gemini-pro"

        Args:
            model: Model identifier in LiteLLM format
            config: Optional configuration dict (temperature, api_key, etc.)

        Returns:
            Configured LM instance

        Example (Lua):
            LM("openai/gpt-6-luna")
            LM("openai/gpt-6-luna", { temperature = 0.7 })
            LM "anthropic/claude-3-5-sonnet-20241022" { temperature = 0.3 }
        """
        from tactus.dspy import configure_lm

        # Note: With unified mocking, mocks are handled at Module/Agent level
        # LM configuration still happens normally; mocks intercept at call time

        # Check if this is curried syntax (config is None, return acceptor)
        if config is None:
            # Return a function that accepts config
            def accept_config(config_override=None):
                config_dict = lua_table_to_dict(config_override) if config_override else {}
                return configure_lm(model, **config_dict)

            # Also allow immediate call without config
            # This handles: LM("openai/gpt-6-luna") with no second arg
            return accept_config

        # Direct call with config: LM("model", {config})
        config_dict = lua_table_to_dict(config)
        return configure_lm(model, **config_dict)

    def _mocks(config):
        """
        Define mock configurations for tools and agents.

        Example usage:
            Mocks {
                -- Tool mocks
                search = {
                    returns = {results = {"mocked result"}}
                },
                get_time = {
                    temporal = {
                        {time = "10:00"},
                        {time = "11:00"},
                        {time = "12:00"}
                    }
                },
                translate = {
                    conditional = {
                        {when = {text = "hello"}, returns = {translation = "hola"}},
                        {when = {text = "goodbye"}, returns = {translation = "adiós"}}
                    }
                },

                -- Agent mocks (specifies what tool calls to simulate)
                my_agent = {
                    tool_calls = {
                        {tool = "search", args = {query = "test"}},
                        {tool = "done", args = {reason = "completed"}}
                    },
                    message = "I found the results."
                }
            }

        Args:
            config: Lua table containing mock definitions
        """
        if config is None:
            return

        config_dict = lua_table_to_dict(config)

        # Register mock configurations with the builder
        for name, mock_config in config_dict.items():
            if not isinstance(mock_config, dict):
                continue

            # Agent mocks can be message-only, tool_calls-only, or both.
            if any(k in mock_config for k in ("tool_calls", "message", "data", "usage")):
                agent_config = {
                    "tool_calls": mock_config.get("tool_calls", []),
                    "message": mock_config.get("message", ""),
                    "data": mock_config.get("data", {}),
                    "usage": mock_config.get("usage", {}),
                    "temporal": mock_config.get("temporal", []),
                }
                builder.register_agent_mock(name, agent_config)
                continue

            # Tool mocks use explicit keys.
            tool_mock_keys = {"returns", "temporal", "conditional", "error"}
            if any(key in mock_config for key in tool_mock_keys):
                # Convert DSL syntax to MockConfig format
                processed_config = {}

                # Conditional answers with a static answer for everything else
                if "returns" in mock_config and "conditional" in mock_config:
                    processed_config["static_result"] = mock_config["returns"]
                    processed_config["conditional_mocks"] = [
                        {"when": conditional["when"], "return": conditional["returns"]}
                        for conditional in mock_config["conditional"]
                        if isinstance(conditional, dict)
                        and "when" in conditional
                        and "returns" in conditional
                    ]

                # Static mocking with 'returns' key
                elif "returns" in mock_config:
                    processed_config["output"] = mock_config["returns"]

                # Temporal mocking
                elif "temporal" in mock_config:
                    processed_config["temporal"] = mock_config["temporal"]

                # Conditional mocking
                elif "conditional" in mock_config:
                    # Convert DSL conditional format to MockManager format
                    conditionals = []
                    for conditional in mock_config["conditional"]:
                        if (
                            isinstance(conditional, dict)
                            and "when" in conditional
                            and "returns" in conditional
                        ):
                            conditionals.append(
                                {
                                    "when": conditional["when"],
                                    "return": conditional["returns"],
                                }
                            )
                    processed_config["conditional_mocks"] = conditionals

                # Error simulation (fallback when no other tool mock key matched)
                else:
                    processed_config["error"] = mock_config["error"]

                # Register the tool mock configuration
                builder.register_mock(name, processed_config)
                # Also apply the mock immediately when a MockManager is available.
                # This is important for test contexts that execute .tac files to
                # load custom Step() handlers (they don't run the full runtime
                # parse->apply-mocks pipeline).
                if mock_manager is not None:
                    try:
                        mock_manager.register_mock(name, processed_config)
                        mock_manager.enable_mock(name)
                    except Exception:
                        # Mocks should never break parsing; runtime will still see
                        # builder.registry.mocks and can apply them later.
                        pass
                continue

            # Otherwise, ignore unknown mock config.
            continue

    def _dspy_history(messages=None):
        """
        Create a History for managing conversation messages.

        History is used to track multi-turn conversations and can be
        passed to Modules as an input field.

        Returns an object with methods:
        - add(message): Add a message to history
        - get(): Get all messages
        - clear(): Clear all messages

        Example (Lua):
            -- Create history
            local history = History()

            -- Add messages
            history.add({ question = "What is 2+2?", answer = "4" })

            -- Get messages
            local messages = history.get()

            -- Clear
            history.clear()
        """
        from tactus.dspy import create_history

        if messages is not None:
            message_entries = lua_table_to_dict(messages)
            return create_history(message_entries)
        return create_history()

    class TactusMessage:
        """
        First-class Message primitive for conversation history.

        Represents a single message in a conversation with validated role and content.
        """

        VALID_ROLES = {"user", "assistant", "system"}

        lua_readable_attribute_names = frozenset({"role", "content", "metadata", "to_dict"})

        def __init__(self, role: str, content: str, **metadata):
            if role not in self.VALID_ROLES:
                raise ValueError(
                    f"Invalid role '{role}'. Must be one of: {', '.join(self.VALID_ROLES)}"
                )
            self.role = role
            self.content = content
            self.metadata = metadata

        def to_dict(self):
            """Convert to dict format for history/DSPy."""
            result = {"role": self.role, "content": self.content}
            if self.metadata:
                result.update(self.metadata)
            return result

        def __repr__(self):
            content_preview = self.content[:50] + "..." if len(self.content) > 50 else self.content
            return f"Message(role='{self.role}', content='{content_preview}')"

    def _message(config):
        """
        Create a Message for use in conversation history.

        Message is a first-class primitive representing a single message
        in a multi-turn conversation. It validates role and provides
        a clean API for building conversation history.

        Valid roles: user, assistant, system

        Example (Lua):
            -- Create messages
            msg = Message {role = "user", content = "Hello"}
            msg = Message {role = "assistant", content = "Hi there!"}
            msg = Message {role = "system", content = "You are helpful"}

            -- Add to history
            history.add(msg)

        Args:
            config: Table with 'role' and 'content' fields

        Returns:
            TactusMessage instance
        """
        config_dict = lua_table_to_dict(config)

        role = config_dict.get("role")
        content = config_dict.get("content")

        if not role:
            raise ValueError("Message requires 'role' field")
        if not content:
            raise ValueError("Message requires 'content' field")

        # Extract any additional metadata
        metadata = {
            key: value for key, value in config_dict.items() if key not in ("role", "content")
        }

        return TactusMessage(role, content, **metadata)

    def _module(module_name: str, config=None):
        """
        Create a DSPy Module with a given strategy.

        Supports curried syntax: Module "name" { signature = "...", strategy = "predict" }

        Strategies:
        - "predict": Direct prediction using dspy.Predict
        - "chain_of_thought": Reasoning with dspy.ChainOfThought

        Args:
            module_name: Name for this module (used for tracking)
            config: Optional config dict (for old syntax)

        Returns:
            A callable TactusModule instance

        Example (Lua):
            -- Create a module
            local qa = Module "qa" {
                signature = "question -> answer",
                strategy = "predict"
            }

            -- Call the module
            local result = qa({ question = "What is 2+2?" })
            -- result.answer == "4"
        """
        from tactus.dspy import create_module

        # Check if this is old-style 2-argument call
        if config is not None:
            config_dict = lua_table_to_dict(config)
            return create_module(
                module_name, config_dict, registry=builder.registry, mock_manager=mock_manager
            )

        # New curried syntax - return a function that accepts config
        def accept_config(config):
            """Accept config and create module."""
            config_dict = lua_table_to_dict(config)
            return create_module(
                module_name, config_dict, registry=builder.registry, mock_manager=mock_manager
            )

        return accept_config

    def _get_current_lm():
        """
        Get the currently configured Language Model.

        Returns:
            The current LM instance or None if not configured
        """
        from tactus.dspy import get_current_lm

        return get_current_lm()

    def _dspy_agent(config=None):
        """
        Create a DSPy Agent.

        Supports curried syntax: DSPyAgent { system_prompt = "...", ... }

        Args:
            config: Optional config dict

        Returns:
            A DSPyAgentHandle instance

        Example (Lua):
            local agent = DSPyAgent {
                system_prompt = "You are a helpful assistant"
            }

            -- Use the agent
            local result = agent:turn({ input = "Hello" })
        """
        from tactus.dspy import create_dspy_agent

        # If config provided directly, create agent
        if config is not None:
            config_dict = lua_table_to_dict(config)
            # Generate a unique name if not provided
            agent_name = config_dict.pop("name", "dspy_agent")
            return create_dspy_agent(
                agent_name, config_dict, registry=builder.registry, mock_manager=mock_manager
            )

        # Curried form - return function that accepts config
        def accept_config(config):
            """Accept config and create DSPy agent."""
            config_dict = lua_table_to_dict(config)
            agent_name = config_dict.pop("name", "dspy_agent")
            return create_dspy_agent(
                agent_name, config_dict, registry=builder.registry, mock_manager=mock_manager
            )

        return accept_config

    # ========================================================================
    # NEW SYNTAX SUPPORT - Phase B
    # ========================================================================

    # Create MCP namespace for accessing MCP server tools
    class McpServerNamespace:
        """Namespace for a specific MCP server's tools."""

        lua_readable_attribute_names = EveryPublicAttributeName()

        def __init__(self, server_name: str):
            self.server_name = server_name

        def __getattr__(self, tool_name: str):
            """Dynamically create tool handles for MCP tools."""
            from tactus.primitives.tool_handle import ToolHandle

            full_name = f"mcp.{self.server_name}.{tool_name}"

            # Return existing handle if already created
            if full_name in _tool_registry:
                return _tool_registry[full_name]

            # Create a placeholder handler - will be replaced by runtime
            def mcp_placeholder_handler(args):
                raise RuntimeError(
                    f"MCP tool '{full_name}' not connected. "
                    f"Configure MCP server '{self.server_name}' in runtime."
                )

            # Register the tool with MCP source info
            config = {
                "description": f"MCP tool from {self.server_name}",
                "source": full_name,
                "mcp_server": self.server_name,
                "mcp_tool": tool_name,
            }
            builder.register_tool(full_name, config, mcp_placeholder_handler)

            # Create and register handle
            handle = ToolHandle(full_name, mcp_placeholder_handler, tool_primitive)
            _tool_registry[full_name] = handle
            return handle

    class McpNamespace:
        """
        Namespace for MCP server tools.

        Supports syntax like:
            read_file = mcp.filesystem.read_file
            search = mcp.brave_search.search

        The tool handle is created as a placeholder that will be
        connected to the actual MCP server at runtime.
        """

        lua_readable_attribute_names = EveryPublicAttributeName()

        def __getattr__(self, server_name: str):
            """Return a server namespace for the given MCP server."""
            return McpServerNamespace(server_name)

    _mcp_namespace = McpNamespace()

    def _new_tool(name_or_config=None):
        """
        New Tool factory for assignment-based syntax.

        Syntax:
            multiply = Tool {
                description = "Multiply two numbers",
                input = {
                    a = field.number{required = true},
                    b = field.number{required = true}
                },
                function(args)
                    return args.a * args.b
                end
            }

        The name is captured via assignment interception.

        Args:
            name_or_config: Configuration table

        Returns:
            ToolHandle that will be assigned to a variable (or returned directly)
        """
        from tactus.primitives.tool_handle import ToolHandle

        if isinstance(name_or_config, str):
            raise TypeError(
                "Curried Tool syntax is not supported. Use assignment syntax: my_tool = Tool { ... }, "
                'or provide an explicit name in the config: Tool { name = "my_tool", ... }.'
            )

        # Handle direct config syntax: multiply = Tool { ... }
        config = name_or_config
        if config is None:
            raise TypeError("Tool requires a configuration table")

        # Extract function from config
        handler_function = None
        if hasattr(config, "__getitem__"):
            for index in range(1, 10):
                try:
                    candidate_item = config[index]
                    if callable(candidate_item):
                        handler_function = candidate_item
                        config[index] = None
                        break
                except (KeyError, TypeError, IndexError):
                    break

        # Convert to dict
        config_dict = lua_table_to_dict(config)

        # Clean up None values from function extraction
        if isinstance(config_dict, list):
            # Ignore extra positional entries that can't be mapped to config fields.
            config_dict = {}

        # Normalize empty schemas (lua {} -> python []) so tools treat empty schemas
        # as empty objects, not arrays.
        if isinstance(config_dict, dict):
            config_dict["input"] = _normalize_schema(config_dict.get("input", {}))
            config_dict["output"] = _normalize_schema(config_dict.get("output", {}))

        # Check for legacy handler field
        if handler_function is None and isinstance(config_dict, dict):
            handler_function = config_dict.pop("handler", None)

        # Tool sources: allow `use = "..."` (or legacy/internal `source = "..."`) in lieu of a handler.
        source = None
        if isinstance(config_dict, dict):
            source = config_dict.pop("use", None)
            if source is not None:
                if "source" in config_dict:
                    raise TypeError("Tool cannot specify both 'use' and 'source'")
                config_dict["source"] = source
            else:
                source = config_dict.get("source")

        if handler_function is not None and isinstance(source, str) and source.strip():
            raise TypeError("Tool cannot specify both a function and 'use = \"...\"'")

        is_source_tool = (
            handler_function is None and isinstance(source, str) and bool(source.strip())
        )

        if handler_function is None and not is_source_tool:
            raise TypeError(
                "Tool requires either a function or 'use = \"...\"'. "
                'Example: my_tool = Tool { use = "broker.host.ping" }'
            )

        # Optional explicit tool name (primarily for `return Tool { ... }` cases).
        explicit_name = None
        if isinstance(config_dict, dict):
            explicit_name = config_dict.pop("name", None)
            if explicit_name is not None and not isinstance(explicit_name, str):
                raise TypeError("Tool 'name' must be a string")
            if isinstance(explicit_name, str) and not explicit_name.strip():
                raise TypeError("Tool 'name' cannot be empty")

        # Generate a temporary name - will be replaced when assigned
        import uuid

        temporary_name = (
            explicit_name.strip()
            if isinstance(explicit_name, str)
            else f"_temp_tool_{uuid.uuid4().hex[:8]}"
        )

        if is_source_tool:
            import asyncio
            import threading

            source_str = source.strip()
            handle_reference = {"handle": None}

            def source_tool_handler(args):
                # Resolve at call time so runtime toolsets are available.
                if tool_primitive is None:
                    raise RuntimeError("Tool not available (tool primitive missing)")

                runtime = getattr(tool_primitive, "_runtime", None)
                if runtime is None:
                    raise RuntimeError("Tool not available (runtime not connected)")

                resolved_name = (
                    handle_reference["handle"].name
                    if handle_reference["handle"]
                    else temporary_name
                )
                toolset = runtime.toolset_registry.get(resolved_name)
                if toolset is None:
                    raise RuntimeError(
                        f"Tool '{resolved_name}' not resolved from source '{source_str}'"
                    )

                tool_function = tool_primitive._extract_tool_function(toolset, resolved_name)

                # Support both tool_fn(**kwargs) and tool_fn(args_dict) styles.
                # Prefer kwargs (pydantic-ai Tool functions) then fall back to dict.
                if hasattr(args, "items"):
                    args_dict = lua_table_to_dict(args)
                else:
                    args_dict = args or {}
                if not isinstance(args_dict, dict):
                    raise TypeError("Tool args must be an object/table")

                if asyncio.iscoroutinefunction(tool_function):

                    def run_coroutine_in_thread(coro):
                        try:
                            asyncio.get_running_loop()
                        except RuntimeError:
                            return asyncio.run(coro)

                        result_container = {"value": None, "exception": None}

                        def run_in_thread():
                            try:
                                result_container["value"] = asyncio.run(coro)
                            except Exception as error:
                                result_container["exception"] = error

                        thread = threading.Thread(target=run_in_thread)
                        thread.start()
                        thread.join()

                        if result_container["exception"] is not None:
                            raise result_container["exception"]
                        return result_container["value"]

                    try:
                        return run_coroutine_in_thread(tool_function(**args_dict))
                    except TypeError:
                        return run_coroutine_in_thread(tool_function(args_dict))

                try:
                    return tool_function(**args_dict)
                except TypeError:
                    return tool_function(args_dict)

            handler_function = source_tool_handler

        # Register tool
        builder.register_tool(temporary_name, config_dict, handler_function)
        handle = ToolHandle(
            temporary_name,
            handler_function,
            tool_primitive,
            record_calls=not is_source_tool,
            input_schema=config_dict.get("input") if isinstance(config_dict, dict) else None,
        )

        # Store in registry with temp name
        _tool_registry[temporary_name] = handle

        if is_source_tool:
            handle_reference["handle"] = handle

        return handle

    def _new_context(name_or_config=None) -> ContextHandle:
        """
        New Context factory for assignment-based syntax.

        Syntax:
            support_context = Context {
                policy = { ... },
                messages = { ... }
            }
        """
        if isinstance(name_or_config, str):
            raise TypeError(
                "Curried Context syntax is not supported. Use assignment syntax: "
                "my_context = Context { ... }."
            )

        config = name_or_config
        if config is None:
            raise TypeError("Context requires a configuration table")

        config_dict = lua_table_to_dict(config)
        if isinstance(config_dict, list) and len(config_dict) == 0:
            config_dict = {}

        explicit_name = None
        if isinstance(config_dict, dict):
            explicit_name = config_dict.pop("name", None)
            if explicit_name is not None and not isinstance(explicit_name, str):
                raise TypeError("Context 'name' must be a string")
            if isinstance(explicit_name, str) and not explicit_name.strip():
                raise TypeError("Context 'name' cannot be empty")

            packs = config_dict.get("packs")

            if isinstance(packs, list):
                config_dict["packs"] = [_normalize_context_pack_entry(pack) for pack in packs]
            elif packs is not None:
                config_dict["packs"] = [_normalize_context_pack_entry(packs)]

            policy = config_dict.get("policy")
            if isinstance(policy, dict):
                compactor_value = policy.get("compactor")
                if hasattr(compactor_value, "name"):
                    policy["compactor"] = compactor_value.name

        import uuid

        temporary_name = (
            explicit_name.strip()
            if isinstance(explicit_name, str)
            else f"_temp_context_{uuid.uuid4().hex[:8]}"
        )

        builder.register_context(temporary_name, config_dict)
        handle = ContextHandle(temporary_name)
        _context_registry[temporary_name] = handle
        return handle

    def _new_corpus(name_or_config=None) -> CorpusHandle:
        """
        New Corpus factory for assignment-based syntax.
        """
        if isinstance(name_or_config, str):
            raise TypeError(
                "Curried Corpus syntax is not supported. Use assignment syntax: "
                "my_corpus = Corpus { ... }."
            )

        config = name_or_config
        if config is None:
            raise TypeError("Corpus requires a configuration table")

        config_dict = lua_table_to_dict(config)
        if isinstance(config_dict, list) and len(config_dict) == 0:
            config_dict = {}

        if isinstance(config_dict, dict):
            if "root" in config_dict and "corpus_root" not in config_dict:
                config_dict["corpus_root"] = config_dict.pop("root")

        if isinstance(config_dict, dict):
            configuration = config_dict.get("configuration")
            if isinstance(configuration, dict):
                pipeline = configuration.get("pipeline")
                if isinstance(pipeline, list) and len(pipeline) == 0:
                    configuration["pipeline"] = {}

        explicit_name = None
        if isinstance(config_dict, dict):
            explicit_name = config_dict.pop("name", None)
            if explicit_name is not None and not isinstance(explicit_name, str):
                raise TypeError("Corpus 'name' must be a string")
            if isinstance(explicit_name, str) and not explicit_name.strip():
                raise TypeError("Corpus 'name' cannot be empty")

        import uuid

        temporary_name = (
            explicit_name.strip()
            if isinstance(explicit_name, str)
            else f"_temp_corpus_{uuid.uuid4().hex[:8]}"
        )

        builder.register_corpus(temporary_name, config_dict)
        handle = CorpusHandle(temporary_name)
        _corpus_registry[temporary_name] = handle
        return handle

    def _new_retriever(name_or_config=None) -> RetrieverHandle:
        """
        New Retriever factory for assignment-based syntax.
        """
        if isinstance(name_or_config, str):
            raise TypeError(
                "Curried Retriever syntax is not supported. Use assignment syntax: "
                "my_retriever = Retriever { ... }."
            )

        config = name_or_config
        if config is None:
            raise TypeError("Retriever requires a configuration table")

        config_dict = lua_table_to_dict(config)
        if isinstance(config_dict, list) and len(config_dict) == 0:
            config_dict = {}

        if isinstance(config_dict, dict):
            config_dict["corpus"] = _normalize_handle_name(config_dict.get("corpus"))

        explicit_name = None
        if isinstance(config_dict, dict):
            explicit_name = config_dict.pop("name", None)
            if explicit_name is not None and not isinstance(explicit_name, str):
                raise TypeError("Retriever 'name' must be a string")
            if isinstance(explicit_name, str) and not explicit_name.strip():
                raise TypeError("Retriever 'name' cannot be empty")

        import uuid

        temporary_name = (
            explicit_name.strip()
            if isinstance(explicit_name, str)
            else f"_temp_retriever_{uuid.uuid4().hex[:8]}"
        )

        builder.register_retriever(temporary_name, config_dict)
        handle = RetrieverHandle(temporary_name)
        _retriever_registry[temporary_name] = handle
        return handle

    def _task_function(function):
        """
        Wrap a callable so Task entries can use call-style syntax without executing immediately.
        """
        if not callable(function):
            raise TypeError("TaskFunction expects a callable")

        def _deferred(args):
            def _runner():
                if hasattr(args, "items"):
                    args_dict = lua_table_to_dict(args)
                else:
                    args_dict = args
                return function(args_dict)

            return _runner

        return _deferred

    def _new_compactor(name_or_config=None) -> CompactorHandle:
        """
        New Compactor factory for assignment-based syntax.
        """
        if isinstance(name_or_config, str):
            raise TypeError(
                "Curried Compactor syntax is not supported. Use assignment syntax: "
                "my_compactor = Compactor { ... }."
            )

        config = name_or_config
        if config is None:
            raise TypeError("Compactor requires a configuration table")

        config_dict = lua_table_to_dict(config)
        if isinstance(config_dict, list) and len(config_dict) == 0:
            config_dict = {}

        explicit_name = None
        if isinstance(config_dict, dict):
            explicit_name = config_dict.pop("name", None)
            if explicit_name is not None and not isinstance(explicit_name, str):
                raise TypeError("Compactor 'name' must be a string")
            if isinstance(explicit_name, str) and not explicit_name.strip():
                raise TypeError("Compactor 'name' cannot be empty")

        import uuid

        temporary_name = (
            explicit_name.strip()
            if isinstance(explicit_name, str)
            else f"_temp_compactor_{uuid.uuid4().hex[:8]}"
        )

        builder.register_compactor(temporary_name, config_dict)
        handle = CompactorHandle(temporary_name)
        _compactor_registry[temporary_name] = handle
        return handle

    def _process_agent_config(agent_name, config):
        """
        Process agent configuration for both curried and direct syntax.

        Args:
            agent_name: Name of the agent
            config: Configuration table

        Returns:
            AgentHandle
        """
        config_dict = lua_table_to_dict(config)

        # No alias support: toolsets -> tools is not supported.
        if "toolsets" in config_dict:
            raise ValueError(
                f"Agent '{agent_name}': 'toolsets' is not supported. Use 'tools' for tool/toolset references."
            )

        # inline_tools: inline tool definitions only (list of dicts with "handler")
        if "inline_tools" in config_dict:
            inline_tools = config_dict["inline_tools"]
            if isinstance(inline_tools, (list, tuple)):
                non_dict_items = [t for t in inline_tools if not isinstance(t, dict)]
                if non_dict_items:
                    raise ValueError(
                        f"Agent '{agent_name}': 'inline_tools' must be a list of inline tool definitions."
                    )
            elif inline_tools is not None:
                raise ValueError(
                    f"Agent '{agent_name}': 'inline_tools' must be a list of inline tool definitions."
                )

        # tools: tool/toolset references and toolset expressions (filter dicts)
        if "tools" in config_dict:
            tool_references = config_dict["tools"]
            if isinstance(tool_references, (list, tuple)):
                normalized = []
                for tool_entry in tool_references:
                    if isinstance(tool_entry, dict):
                        if "handler" in tool_entry:
                            raise ValueError(
                                f"Agent '{agent_name}': inline tool definitions must be in 'inline_tools', not 'tools'."
                            )
                        normalized.append(tool_entry)
                        continue
                    if hasattr(tool_entry, "name"):  # ToolHandle or ToolsetHandle
                        normalized.append(tool_entry.name)
                    else:
                        normalized.append(tool_entry)
                config_dict["tools"] = normalized

        if "context" in config_dict:
            context_value = config_dict["context"]
            if hasattr(context_value, "name"):
                config_dict["context"] = context_value.name

        # Extract input schema if present
        input_schema = None
        if "input" in config_dict:
            input_config = config_dict["input"]
            if isinstance(input_config, dict):
                input_schema = input_config
                config_dict["input_schema"] = input_schema
                del config_dict["input"]

        # Extract output schema if present
        output_schema = None
        if "output" in config_dict:
            output_config = config_dict["output"]
            if isinstance(output_config, dict):
                output_schema = output_config
                config_dict["output_schema"] = output_schema
                del config_dict["output"]

        # No compatibility aliases: session -> message_history is not supported.
        if "session" in config_dict:
            raise ValueError(
                f"Agent '{agent_name}': 'session' is not supported. Use 'message_history'."
            )

        # Register agent with provided name
        builder.register_agent(agent_name, config_dict, output_schema)

        # Create handle
        handle = AgentHandle(agent_name)

        # If we have runtime context, create the agent primitive immediately

        logger.debug(
            f"[AGENT_CREATION] Agent '{agent_name}': runtime_context={bool(_runtime_context)}, has_log_handler={('log_handler' in _runtime_context) if _runtime_context else False}"
        )

        if _runtime_context:
            from tactus.dspy.agent import create_dspy_agent

            logger.debug(f"[AGENT_CREATION] Attempting immediate creation for agent '{agent_name}'")

            try:
                # Create the actual agent primitive NOW
                # Note: builder.register_agent adds 'name' to config_dict, but create_dspy_agent
                # expects name as a separate parameter. We need to pass config without 'name'.
                agent_config = {k: v for k, v in config_dict.items() if k != "name"}

                # Agent DSL uses `tools` for tool/toolset references; the DSPy agent config uses
                # `toolsets` for the resolved toolsets list.
                if "tools" in agent_config and "toolsets" not in agent_config:
                    agent_config["toolsets"] = agent_config["tools"]
                    del agent_config["tools"]

                # Pre-process model format: combine provider and model into "provider:model"
                # This matches what _setup_agents does
                if "provider" in agent_config and "model" in agent_config:
                    provider = agent_config["provider"]
                    model_id = agent_config["model"]
                    agent_config["model"] = f"{provider}:{model_id}"

                # Add log_handler from runtime context
                if "log_handler" in _runtime_context:
                    agent_config["log_handler"] = _runtime_context["log_handler"]
                if (
                    _runtime_context.get("reasoning_effort") is not None
                    and "reasoning_effort" not in agent_config
                ):
                    agent_config["reasoning_effort"] = _runtime_context["reasoning_effort"]
                if (
                    _runtime_context.get("verbosity") is not None
                    and "verbosity" not in agent_config
                ):
                    agent_config["verbosity"] = _runtime_context["verbosity"]
                if (
                    _runtime_context.get("max_tokens") is not None
                    and "max_tokens" not in agent_config
                ):
                    agent_config["max_tokens"] = _runtime_context["max_tokens"]
                if (
                    _runtime_context.get("temperature") is not None
                    and "temperature" not in agent_config
                ):
                    agent_config["temperature"] = _runtime_context["temperature"]

                agent_primitive = create_dspy_agent(
                    agent_name,
                    agent_config,
                    registry=builder.registry,
                    mock_manager=_runtime_context.get("mock_manager"),
                )

                # Set tool_primitive for mock tool call recording
                tool_primitive = _runtime_context.get("tool_primitive")
                if tool_primitive:
                    agent_primitive._tool_primitive = tool_primitive

                # Connect handle to primitive immediately
                handle._set_primitive(
                    agent_primitive, execution_context=_runtime_context.get("execution_context")
                )
                logger.debug(
                    f"[AGENT_CREATION] Agent '{agent_name}' created immediately during declaration, has_log_handler={hasattr(agent_primitive, 'log_handler') and agent_primitive.log_handler is not None}"
                )

                # Store primitive in a dict so runtime can access it later
                if "_created_agents" not in _runtime_context:
                    _runtime_context["_created_agents"] = {}
                _runtime_context["_created_agents"][agent_name] = agent_primitive
                logger.debug(
                    f"[AGENT_CREATION] Stored agent '{agent_name}' in _created_agents dict"
                )

            except Exception as error:
                logger.error(
                    f"[AGENT_CREATION] Failed to create agent '{agent_name}' immediately: {error}",
                    exc_info=True,
                )
                # Fall back to two-phase initialization if immediate creation fails

        # Register handle for lookup
        _agent_registry[agent_name] = handle

        return handle

    def _new_agent(name_or_config=None):
        """
        New Agent factory for assignment-based and curried syntax.

        Supports both:
        1. Assignment syntax: greeter = Agent { ... }
        2. Curried syntax: Agent "calculator" { ... }

        New syntax:
            greeter = Agent {
                provider = "openai",
                system_prompt = "...",
                tools = {done, multiply},
            }

        The name is captured via assignment interception.

        Args:
            name_or_config: Either a string name (curried) or configuration table

        Returns:
            AgentHandle that will be assigned to variable, or curried function
        """
        # Handle string argument: either curried declaration or lookup
        if isinstance(name_or_config, str):
            agent_name = name_or_config
            # Check if agent already exists - if so, it's a lookup
            if agent_name in _agent_registry:
                return _agent_registry[agent_name]

            # Otherwise, return curried function for declaration
            def accept_config(config):
                return _process_agent_config(agent_name, config)

            return accept_config

        # Handle direct config syntax: greeter = Agent { ... }
        config = name_or_config
        if config is None:
            raise TypeError("Agent requires a configuration table")

        config_dict = lua_table_to_dict(config)

        # No alias support: toolsets -> tools is not supported.
        if "toolsets" in config_dict:
            raise ValueError("Agent: 'toolsets' is not supported. Use 'tools'.")

        # inline_tools: inline tool definitions only (list of dicts with "handler")
        if "inline_tools" in config_dict:
            inline_tools = config_dict["inline_tools"]
            if isinstance(inline_tools, (list, tuple)):
                non_dict_items = [t for t in inline_tools if not isinstance(t, dict)]
                if non_dict_items:
                    raise ValueError(
                        "Agent: 'inline_tools' must be a list of inline tool definitions."
                    )
            elif inline_tools is not None:
                raise ValueError("Agent: 'inline_tools' must be a list of inline tool definitions.")

        # tools: tool/toolset references and toolset expressions (filter dicts)
        if "tools" in config_dict:
            tool_references = config_dict["tools"]
            if isinstance(tool_references, (list, tuple)):
                normalized = []
                for tool_entry in tool_references:
                    if isinstance(tool_entry, dict):
                        if "handler" in tool_entry:
                            raise ValueError(
                                "Agent: inline tool definitions must be in 'inline_tools', not 'tools'."
                            )
                        normalized.append(tool_entry)
                        continue
                    if hasattr(tool_entry, "name"):  # ToolHandle or ToolsetHandle
                        normalized.append(tool_entry.name)
                    else:
                        normalized.append(tool_entry)
                config_dict["tools"] = normalized

        if "context" in config_dict:
            context_value = config_dict["context"]
            if hasattr(context_value, "name"):
                config_dict["context"] = context_value.name

        # Extract input schema if present
        input_schema = None
        if "input" in config_dict:
            input_config = config_dict["input"]
            if isinstance(input_config, dict):
                input_schema = input_config
                config_dict["input_schema"] = input_schema
                del config_dict["input"]

        # Extract output schema if present
        output_schema = None
        if "output" in config_dict:
            output_config = config_dict["output"]
            if isinstance(output_config, dict):
                output_schema = output_config
                config_dict["output_schema"] = output_schema
                del config_dict["output"]

        # No compatibility aliases: session -> message_history is not supported.
        if "session" in config_dict:
            raise ValueError("Agent: 'session' is not supported. Use 'message_history'.")

        # Generate a temporary name - will be replaced when assigned
        import uuid

        temporary_agent_name = f"_temp_agent_{uuid.uuid4().hex[:8]}"

        # Register agent
        builder.register_agent(temporary_agent_name, config_dict, output_schema)

        # Create handle
        handle = AgentHandle(temporary_agent_name)

        # If we have runtime context, create the agent primitive immediately

        logger.debug(
            f"[AGENT_CREATION] Agent '{temporary_agent_name}': runtime_context={bool(_runtime_context)}, has_log_handler={('log_handler' in _runtime_context) if _runtime_context else False}"
        )

        if _runtime_context:
            from tactus.dspy.agent import create_dspy_agent

            logger.debug(
                f"[AGENT_CREATION] Attempting immediate creation for agent '{temporary_agent_name}'"
            )

            try:
                # Create the actual agent primitive NOW
                # Note: builder.register_agent adds 'name' to config_dict, but create_dspy_agent
                # expects name as a separate parameter. We need to pass config without 'name'.
                agent_config = {k: v for k, v in config_dict.items() if k != "name"}

                # Pre-process model format: combine provider and model into "provider:model"
                # This matches what _setup_agents does
                if "provider" in agent_config and "model" in agent_config:
                    provider = agent_config["provider"]
                    model_id = agent_config["model"]
                    agent_config["model"] = f"{provider}:{model_id}"

                # Add log_handler from runtime context
                if "log_handler" in _runtime_context:
                    agent_config["log_handler"] = _runtime_context["log_handler"]
                if (
                    _runtime_context.get("reasoning_effort") is not None
                    and "reasoning_effort" not in agent_config
                ):
                    agent_config["reasoning_effort"] = _runtime_context["reasoning_effort"]
                if (
                    _runtime_context.get("verbosity") is not None
                    and "verbosity" not in agent_config
                ):
                    agent_config["verbosity"] = _runtime_context["verbosity"]
                if (
                    _runtime_context.get("max_tokens") is not None
                    and "max_tokens" not in agent_config
                ):
                    agent_config["max_tokens"] = _runtime_context["max_tokens"]
                if (
                    _runtime_context.get("temperature") is not None
                    and "temperature" not in agent_config
                ):
                    agent_config["temperature"] = _runtime_context["temperature"]

                logger.debug(
                    f"[AGENT_CREATION] Creating agent immediately: name={temporary_agent_name}, has_log_handler={'log_handler' in agent_config}"
                )
                agent_primitive = create_dspy_agent(
                    temporary_agent_name,
                    agent_config,
                    registry=builder.registry,
                    mock_manager=_runtime_context.get("mock_manager"),
                )

                # Set tool_primitive for mock tool call recording
                tool_primitive = _runtime_context.get("tool_primitive")
                if tool_primitive:
                    agent_primitive._tool_primitive = tool_primitive

                # Connect handle to primitive immediately
                handle._set_primitive(
                    agent_primitive, execution_context=_runtime_context.get("execution_context")
                )
                logger.debug(
                    f"[AGENT_CREATION] Agent '{temporary_agent_name}' created immediately during declaration, has_log_handler={hasattr(agent_primitive, 'log_handler') and agent_primitive.log_handler is not None}"
                )

                # Store primitive in a dict so runtime can access it later
                if "_created_agents" not in _runtime_context:
                    _runtime_context["_created_agents"] = {}
                _runtime_context["_created_agents"][temporary_agent_name] = agent_primitive
                logger.debug(
                    f"[AGENT_CREATION] Stored agent '{temporary_agent_name}' in _created_agents dict"
                )

            except Exception as error:
                if isinstance(error, ValueError) and str(error).startswith("LM not configured"):
                    # Two-phase initialization supports late LM setup (common in tests and
                    # simple scripts). Treat this as an expected fallback rather than a hard error.
                    logger.debug(
                        "[AGENT_CREATION] Delayed creation for agent '%s': %s",
                        temporary_agent_name,
                        error,
                    )
                else:
                    logger.error(
                        "[AGENT_CREATION] Failed to create agent '%s' immediately: %s",
                        temporary_agent_name,
                        error,
                        exc_info=True,
                    )
                # Fall back to two-phase initialization if immediate creation fails

        # Register handle for lookup
        _agent_registry[temporary_agent_name] = handle

        return handle

    # Classify is now Tactus-first: the factory function lives in init.tac
    # and is loaded lazily on first use via require("tactus.text.classify").
    _classify_fn = None

    def _new_classify(config=None):
        """
        Classify factory - delegates to the Tactus stdlib classify module.

        Syntax:
            -- One-shot classification
            result = Classify {
                classes = {"Yes", "No"},
                prompt = "Did the agent greet the customer?",
                input = transcript
            }

            -- Reusable classifier
            classifier = Classify {
                classes = {"positive", "negative", "neutral"},
                prompt = "What is the sentiment?"
            }
            result = classifier(text)
        """
        nonlocal _classify_fn
        if config is None:
            raise TypeError("Classify requires a configuration table")

        # Lazy-load the .tac Classify factory on first call
        if _classify_fn is None:
            sandbox = _runtime_context.get("sandbox")
            if sandbox is not None:
                _classify_mod = sandbox.lua.eval('require("tactus.text.classify")')
                # On first require() load, Lua's module loader may return (module, resolved_path).
                # Lupa surfaces that as a Python tuple. We only want the module table.
                if isinstance(_classify_mod, tuple) and _classify_mod:
                    _classify_mod = _classify_mod[0]
                _classify_fn = _classify_mod["Classify"]
            else:
                raise RuntimeError("Classify requires a Lua sandbox (Tactus-first architecture)")

        return _classify_fn(config)

    def _new_classify_procedure(config=None):
        """
        ClassifyProcedure{} - single-Classify procedure factory.

        Eliminates boilerplate by combining Procedure + Classify into one
        declaration for the common case of a score that classifies input text.

        Recommended syntax:
            ClassifyProcedure {
                classes = {"Yes", "No"},
                model = "openai/gpt-6-luna",
                system_message = [[
            Classification instructions...
            ]],
                user_message = [[
            Analyze: <transcript>{{ text }}</transcript>
            ]]
            }

        Legacy syntax (backward compatible):
            ClassifyProcedure {
                classes = {"Yes", "No"},
                model = "openai/gpt-6-luna",
                prompt = [[
            Did the agent greet the customer?
            ]]
            }

        Params:
            classes        -- (required) list of valid classification values
            model          -- (required) model identifier e.g. "openai/gpt-6-luna"
            system_message -- classification instructions (LLM system prompt);
                              string or list of strings (joined with double newlines)
            user_message   -- Jinja2 template for user message;
                              available vars: {{ text }}, {{ metadata.field }}, {{ results }}
            prompt         -- alias for user_message when system_message is present;
                              when used alone, becomes the system prompt (legacy mode)

        Optional params:
            input_field   -- input field name (default: "text")
            temperature   -- forwarded to Classify
            max_tokens    -- forwarded to Classify
            reasoning_effort -- forwarded to Classify
            verbosity     -- forwarded to Classify
            max_retries   -- forwarded to Classify
            name          -- forwarded to Classify (model name for mocking)
        """
        if config is None:
            raise TypeError("ClassifyProcedure requires a configuration table")

        config_dict = lua_table_to_dict(config)
        if isinstance(config_dict, list) and len(config_dict) == 0:
            config_dict = {}

        # Validate required params
        classes = config_dict.get("classes")
        model = config_dict.get("model") or builder.registry.default_model
        if not classes:
            raise TypeError("ClassifyProcedure requires 'classes'")
        if not model:
            raise TypeError(
                "ClassifyProcedure requires 'model' — specify it in the config "
                "or set default_model at the procedure level"
            )
        # If model came from default_model, inject into the Lua config
        # so it flows through to Classify
        if not config_dict.get("model") and model:
            config["model"] = model

        # --- Message parameter resolution ---
        system_message = config_dict.get("system_message")
        user_message = config_dict.get("user_message")
        prompt = config_dict.get("prompt")

        if system_message and user_message:
            pass  # New mode: both explicitly provided
        elif system_message and prompt:
            user_message = prompt  # prompt aliases user_message
        elif prompt and not system_message and not user_message:
            system_message = prompt  # Legacy: prompt is system, raw text as input
            user_message = None
        elif user_message and not system_message:
            raise TypeError(
                "ClassifyProcedure: 'user_message' requires 'system_message'. "
                "Provide system_message with classification instructions."
            )
        else:
            raise TypeError(
                "ClassifyProcedure requires 'system_message' + 'user_message', "
                "or 'prompt' (legacy mode)"
            )

        # --- Normalize messages (string or list-of-strings → string) ---
        def _normalize_message(msg):
            if isinstance(msg, str):
                return msg
            elif isinstance(msg, list):
                return "\n\n".join(str(part) for part in msg)
            return str(msg) if msg is not None else None

        _resolved_system_message = _normalize_message(system_message)
        _user_message_template = _normalize_message(user_message)
        _is_legacy_mode = _user_message_template is None

        # Optional params
        input_field = config_dict.get("input_field", "text")

        # Build schemas — include metadata and results so the runtime passes them through
        input_schema = {
            input_field: FieldDefinition({"type": "string", "required": True}),
            "metadata": FieldDefinition({"type": "object", "required": False}),
            "results": FieldDefinition({"type": "array", "required": False}),
        }
        output_schema = {
            "value": FieldDefinition({"type": "string", "required": False}),
            "explanation": FieldDefinition({"type": "string", "required": False}),
        }

        # Preserve the original native Lua config table so that the classes table
        # remains a native Lua object (required for table.concat/ipairs in LLMClassifier).
        _original_lua_config = config

        # Keys that are ClassifyProcedure-only and should not be forwarded to Classify
        _skip_keys = {"input_field", "system_message", "user_message"}

        def _run(lua_input):
            sandbox = _runtime_context.get("sandbox")
            input_text = lua_input[input_field]

            if _is_legacy_mode:
                classify_input = str(input_text)
            else:
                # Build Jinja2 template context from input
                try:
                    raw_metadata = lua_input["metadata"]
                except (KeyError, TypeError):
                    raw_metadata = None
                try:
                    raw_results = lua_input["results"]
                except (KeyError, TypeError):
                    raw_results = None

                metadata_dict = lua_table_to_dict(raw_metadata) if raw_metadata is not None else {}
                if isinstance(metadata_dict, list) and not metadata_dict:
                    metadata_dict = {}
                results_list = lua_table_to_dict(raw_results) if raw_results is not None else []

                env = Environment(loader=BaseLoader())
                template = env.from_string(_user_message_template)
                classify_input = template.render(
                    text=str(input_text),
                    metadata=metadata_dict,
                    results=results_list,
                )

            # Build Classify config preserving native Lua classes table
            lua_call_config = sandbox.lua.table()
            for key in _original_lua_config.keys():
                if key in _skip_keys:
                    continue
                # In new mode, skip 'prompt' — we replace it with system_message
                if not _is_legacy_mode and key == "prompt":
                    continue
                lua_call_config[key] = _original_lua_config[key]

            # Set system prompt (Classify's 'prompt' key)
            if not _is_legacy_mode:
                lua_call_config["prompt"] = _resolved_system_message

            lua_call_config["input"] = classify_input
            result = _new_classify(lua_call_config)

            value = result["value"]
            explanation = result["explanation"]
            return {
                "value": str(value) if value is not None else "ERROR",
                "explanation": str(explanation) if explanation is not None else "",
            }

        # Register as main procedure (same call _process_procedure_config makes at line 260)
        builder.register_named_procedure("main", _run, input_schema, output_schema, {})

    binding_callback = _make_binding_callback(
        builder,
        _tool_registry,
        _agent_registry,
        _context_registry,
        _corpus_registry,
        _retriever_registry,
        _compactor_registry,
        _runtime_context,
    )

    return {
        # NEW SYNTAX (Phase B+)
        # Note: stdlib tools are accessed via require("tactus.tools.done") etc.
        "mcp": _mcp_namespace,  # Namespace: mcp.filesystem.read_file
        # Core declarations (CamelCase - for definitions AND lookups)
        "Agent": _new_agent,  # NEW syntax - assignment based
        "Model": HybridModel(_model, _Model),
        "Procedure": _procedure,
        "Inbox": InboxNamespace(),
        "Outbox": OutboxNamespace(),
        "On": ReactiveRuleNamespace(),
        "event": FieldRef(()),
        **matcher_stub_functions(),
        "Task": _task,
        "IncludeTasks": _include_tasks,
        "Prompt": _prompt,
        "Toolset": _toolset,
        "Tool": _new_tool,  # NEW syntax - assignment based
        "Context": _new_context,
        "Corpus": _new_corpus,
        "Retriever": _new_retriever,
        "Compactor": _new_compactor,
        "TaskFunction": _task_function,
        "Decision": _new_decision,
        "question": question,
        "Classify": _new_classify,  # NEW stdlib: smart classification with retry
        "ClassifyProcedure": _new_classify_procedure,  # Classify wrapped in standard Procedure
        "Hitl": _hitl,
        "Specification": _specification,
        # BDD Testing
        "Specifications": _specifications,
        "Policy": _policy,
        "Step": _step,
        "Evaluation": _evaluation,
        # Pydantic Evals Integration
        "Evaluations": _evaluations,
        # Mocking
        "Mocks": _mocks,
        # DSPy Integration
        "LM": _lm,
        "get_current_lm": _get_current_lm,
        "Signature": _signature,
        "Module": _module,
        "History": _dspy_history,
        "Message": _message,
        "DSPyAgent": _dspy_agent,
        "_tactus_internal_corpus": _new_corpus,
        "_tactus_internal_retriever": _new_retriever,
        # Script mode (top-level declarations)
        "input": _input,
        "output": _output,
        # Settings
        "default_provider": _default_provider,
        "default_model": _default_model,
        "return_prompt": _return_prompt,
        "error_prompt": _error_prompt,
        "status_prompt": _status_prompt,
        "async": _async,
        "max_depth": _max_depth,
        "max_turns": _max_turns,
        # Context message directives
        "system": _system,
        "user": _user,
        "assistant": _assistant,
        "context": _context_insert,
        "history": _context_history,
        "template": _template,
        # Built-in filters (exposed as a table)
        "filters": {
            "last_n": _last_n,
            "first_n": _first_n,
            "token_budget": _token_budget,
            "head_tokens": _head_tokens,
            "tail_tokens": _tail_tokens,
            "by_role": _by_role,
            "system_prefix": _system_prefix,
            "compose": _compose,
        },
        # Built-in matchers
        "contains": _contains,
        "equals": _equals,
        "matches": _matches,
        # New field builder pattern
        "field": field,
        # Note: Old type functions (string, number, etc.) removed to avoid
        # shadowing Lua built-ins. Use field.string{}, field.number{}, etc.
        # Registries (for runtime to enhance handles)
        "_registries": {
            "agent": _agent_registry,
            "tool": _tool_registry,
            "model": _model_registry,
            "context": _context_registry,
            "corpus": _corpus_registry,
            "retriever": _retriever_registry,
            "compactor": _compactor_registry,
        },
        # Assignment interception callback
        "_tactus_register_binding": binding_callback,
    }


def _make_binding_callback(
    builder: RegistryBuilder,
    tool_registry: dict,
    agent_registry: dict,
    context_registry: dict,
    corpus_registry: dict,
    retriever_registry: dict,
    compactor_registry: dict,
    runtime_context: dict,
):
    """
    Factory to create the binding callback with closure over builder/registries/runtime_context.

    This callback is called by Lua's __newindex metatable when assignments happen.
    """
    from tactus.primitives.handles import (
        CompactorHandle,
        ContextHandle,
        CorpusHandle,
        RetrieverHandle,
    )
    from tactus.primitives.tool_handle import ToolHandle

    callback_logger = logger

    def _tactus_register_binding(name: str, value: Any) -> None:
        """
        Callback for assignment interception in new syntax.

        Called by Lua's __newindex metatable when assignments like:
            multiply = Tool {...}
            greeter = Agent {...}

        For handles with temp names, this renames them to the assigned name
        and re-registers them in the appropriate registry.

        Args:
            name: Variable name being assigned
            value: Value being assigned
        """
        # Check if this is a ToolHandle with a temp name
        if isinstance(value, ToolHandle):
            old_name = value.name
            if old_name.startswith("_temp_tool_"):
                # Rename the tool
                callback_logger.debug(f"Renaming tool '{old_name}' to '{name}'")
                value.name = name

                # Remove old registry entry, add new one
                if old_name in tool_registry:
                    del tool_registry[old_name]
                tool_registry[name] = value

                # Re-register in builder with correct name
                # Tools are stored in builder.registry.lua_tools
                if hasattr(builder, "registry") and old_name in builder.registry.lua_tools:
                    tool_data = builder.registry.lua_tools.pop(old_name)
                    builder.registry.lua_tools[name] = tool_data
                    callback_logger.debug(
                        f"Re-registered tool '{name}' in builder.registry.lua_tools"
                    )
            elif old_name != name:
                raise RuntimeError(
                    f"Tool name mismatch: assigned to '{name}' but tool is named '{old_name}'. "
                    "Remove the Tool config 'name' field or make it match the assigned variable."
                )

        # Check if this is an AgentHandle with a temp name
        if isinstance(value, AgentHandle):
            old_name = value.name
            if old_name.startswith("_temp_agent_"):
                # Rename the agent handle
                callback_logger.debug(f"[AGENT_RENAME] Renaming agent '{old_name}' to '{name}'")
                value.name = name

                # Also rename the underlying primitive if it exists
                if value._primitive is not None:
                    value._primitive.name = name
                    callback_logger.debug(
                        f"[AGENT_RENAME] Updated primitive name: '{old_name}' -> '{name}'"
                    )

                # Remove old registry entry, add new one
                if old_name in agent_registry:
                    del agent_registry[old_name]
                agent_registry[name] = value

                # Re-register in builder with correct name
                # Agents are stored in builder.registry.agents
                if hasattr(builder, "registry") and old_name in builder.registry.agents:
                    agent_data = builder.registry.agents.pop(old_name)
                    builder.registry.agents[name] = agent_data
                    callback_logger.debug(
                        f"[AGENT_RENAME] Re-registered agent '{name}' in builder.registry.agents"
                    )

                # Update _created_agents dict if this agent was immediately created
                if runtime_context and "_created_agents" in runtime_context:
                    if old_name in runtime_context["_created_agents"]:
                        agent_primitive = runtime_context["_created_agents"].pop(old_name)
                        runtime_context["_created_agents"][name] = agent_primitive
                        callback_logger.debug(
                            f"[AGENT_RENAME] Updated _created_agents dict: '{old_name}' -> '{name}'"
                        )

        if isinstance(value, DecisionHandle):
            old_name = value.name
            if old_name.startswith(TEMPORARY_DECISION_NAME_PREFIX):
                value.name = name
                if hasattr(builder, "registry") and old_name in builder.registry.decisions:
                    unnamed_declaration = builder.registry.decisions.pop(old_name)
                    builder.registry.decisions[name] = dataclasses.replace(
                        unnamed_declaration,
                        name=name,
                        warnings=tuple(
                            warning.replace(old_name, name)
                            for warning in unnamed_declaration.warnings
                        ),
                    )
                if runtime_context and old_name in runtime_context.get("_created_decisions", {}):
                    del runtime_context["_created_decisions"][old_name]

        if isinstance(value, ContextHandle):
            old_name = value.name
            if old_name.startswith("_temp_context_"):
                callback_logger.debug(f"Renaming context '{old_name}' to '{name}'")
                value.name = name
                if old_name in context_registry:
                    del context_registry[old_name]
                context_registry[name] = value
                if hasattr(builder, "registry") and old_name in builder.registry.contexts:
                    context_data = builder.registry.contexts.pop(old_name)
                    builder.registry.contexts[name] = context_data
            elif old_name != name:
                raise RuntimeError(
                    f"Context name mismatch: assigned to '{name}' but context is named '{old_name}'. "
                    "Remove the Context config 'name' field or make it match the assigned variable."
                )

        if isinstance(value, CorpusHandle):
            old_name = value.name
            if old_name.startswith("_temp_corpus_"):
                callback_logger.debug(f"Renaming corpus '{old_name}' to '{name}'")
                value.name = name
                if old_name in corpus_registry:
                    del corpus_registry[old_name]
                corpus_registry[name] = value
                if hasattr(builder, "registry") and old_name in builder.registry.corpora:
                    corpus_data = builder.registry.corpora.pop(old_name)
                    builder.registry.corpora[name] = corpus_data
            elif old_name != name:
                raise RuntimeError(
                    f"Corpus name mismatch: assigned to '{name}' but corpus is named '{old_name}'. "
                    "Remove the Corpus config 'name' field or make it match the assigned variable."
                )

        if isinstance(value, RetrieverHandle):
            old_name = value.name
            if old_name.startswith("_temp_retriever_"):
                callback_logger.debug(f"Renaming retriever '{old_name}' to '{name}'")
                value.name = name
                if old_name in retriever_registry:
                    del retriever_registry[old_name]
                retriever_registry[name] = value
                if hasattr(builder, "registry") and old_name in builder.registry.retrievers:
                    retriever_data = builder.registry.retrievers.pop(old_name)
                    builder.registry.retrievers[name] = retriever_data
            elif old_name != name:
                raise RuntimeError(
                    f"Retriever name mismatch: assigned to '{name}' but retriever is named '{old_name}'. "
                    "Remove the Retriever config 'name' field or make it match the assigned variable."
                )

        if isinstance(value, CompactorHandle):
            old_name = value.name
            if old_name.startswith("_temp_compactor_"):
                callback_logger.debug(f"Renaming compactor '{old_name}' to '{name}'")
                value.name = name
                if old_name in compactor_registry:
                    del compactor_registry[old_name]
                compactor_registry[name] = value
                if hasattr(builder, "registry") and old_name in builder.registry.compactors:
                    compactor_data = builder.registry.compactors.pop(old_name)
                    builder.registry.compactors[name] = compactor_data
            elif old_name != name:
                raise RuntimeError(
                    f"Compactor name mismatch: assigned to '{name}' but compactor is named '{old_name}'. "
                    "Remove the Compactor config 'name' field or make it match the assigned variable."
                )

        if hasattr(value, "items"):
            try:
                task_config = lua_table_to_dict(value)
            except Exception:
                task_config = None
            if isinstance(task_config, dict) and task_config.get("__tactus_task_config"):
                if hasattr(builder, "registry") and name not in builder.registry.tasks:
                    if "entry" in task_config and not callable(task_config["entry"]):
                        raise TypeError(f"Task '{name}' entry must be a function")
                    builder.register_task(name, task_config)

                    child_sources = task_config.get("__tactus_child_tasks")
                    if isinstance(child_sources, dict):
                        child_iter = child_sources.items()
                    else:
                        child_iter = value.items()

                    for key, child_value in child_iter:
                        child_name = key if isinstance(key, str) else None
                        if not hasattr(child_value, "items"):
                            continue
                        child_config = lua_table_to_dict(child_value)
                        if not child_name and isinstance(child_config, dict):
                            child_name = child_config.get("__task_name")
                        if child_name and isinstance(child_config, dict):
                            if "entry" in child_config and not callable(child_config["entry"]):
                                raise TypeError(
                                    f"Task '{name}:{child_name}' entry must be a function"
                                )
                            builder.register_task(child_name, child_config, parent=name)

        # Log all assignments for debugging (only at trace level to avoid noise)
        callback_logger.debug(f"Assignment captured: {name} = {type(value).__name__}")

    return _tactus_register_binding
