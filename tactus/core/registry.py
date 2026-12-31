"""
Registry system for Lua DSL declarations.

This module provides Pydantic models for collecting and validating
procedure declarations from .tac files.
"""

import logging
from typing import Any, Dict, Optional, Union

from pydantic import BaseModel, Field, ValidationError, ConfigDict

from tactus.core.context_models import (
    CompactorDeclaration,
    ContextDeclaration,
    CorpusDeclaration,
    RetrieverDeclaration,
)

logger = logging.getLogger(__name__)


class OutputFieldDeclaration(BaseModel):
    """Output field declaration from DSL."""

    name: str
    field_type: str = Field(alias="type")  # string, number, boolean, array, object
    required: bool = False
    description: Optional[str] = None

    model_config = ConfigDict(populate_by_name=True)


class MessageHistoryConfiguration(BaseModel):
    """Message history configuration for agents.

    Aligned with pydantic-ai's message_history concept.
    """

    source: str = "own"  # "own", "shared", or another agent's name
    filter: Optional[Any] = None  # Lua function reference or filter name


class AgentOutputSchema(BaseModel):
    """Maps to Pydantic AI's output."""

    fields: dict[str, OutputFieldDeclaration] = Field(default_factory=dict)


class AgentDeclaration(BaseModel):
    """Agent declaration from DSL."""

    name: str
    provider: Optional[str] = None
    model: Union[str, Dict[str, Any]] = "gpt-6-luna"
    system_prompt: Union[str, Any]  # String with {markers} or Lua function
    initial_message: Optional[str] = None
    tools: list[Any] = Field(default_factory=list)  # Tool/toolset references and expressions
    inline_tools: list[dict[str, Any]] = Field(default_factory=list)  # Inline tool definitions
    output: Optional[AgentOutputSchema] = None  # Aligned with pydantic-ai
    message_history: Optional[MessageHistoryConfiguration] = None
    max_turns: int = 50
    disable_streaming: bool = (
        False  # Disable streaming for models that don't support tools in streaming mode
    )
    temperature: Optional[float] = None
    max_tokens: Optional[int] = None
    model_type: Optional[str] = None  # e.g., "chat", "responses" for reasoning models
    steering_enabled: bool = True

    model_config = ConfigDict(extra="allow")


class HITLDeclaration(BaseModel):
    """Human-in-the-loop interaction point declaration."""

    name: str
    hitl_type: str = Field(alias="type")  # approval, input, review
    message: str
    timeout: Optional[int] = None
    default: Any = None
    options: Optional[list[dict[str, Any]]] = None

    model_config = ConfigDict(populate_by_name=True)


class ScenarioDeclaration(BaseModel):
    """BDD scenario declaration."""

    name: str
    given: dict[str, Any] = Field(default_factory=dict)
    when: Optional[str] = None  # defaults to "procedure_completes"
    then_output: Optional[Dict[str, Any]] = None
    then_state: Optional[Dict[str, Any]] = None
    mocks: dict[str, Any] = Field(default_factory=dict)  # tool_name -> response


class SpecificationDeclaration(BaseModel):
    """BDD specification declaration."""

    name: str
    scenarios: list[ScenarioDeclaration] = Field(default_factory=list)


class DependencyDeclaration(BaseModel):
    """Dependency declaration from DSL."""

    name: str
    dependency_type: str = Field(alias="type")  # http_client, postgres, redis
    config: dict[str, Any] = Field(default_factory=dict)  # Configuration dict

    model_config = ConfigDict(populate_by_name=True)


class AgentMockConfig(BaseModel):
    """Mock configuration for an agent's behavior.

    Specifies what tool calls the agent should simulate when mocking is enabled.
    This allows agent-based tests to pass in CI without making real LLM calls.
    """

    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    # List of tool calls to simulate: [{"tool": "done", "args": {"reason": "..."}}, ...]
    message: str = ""  # The agent's final message response
    data: dict[str, Any] = Field(
        default_factory=dict,
        description="Optional structured response payload (exposed as result.data in Lua)",
    )
    usage: dict[str, Any] = Field(
        default_factory=dict,
        description="Optional token usage payload (exposed as result.usage in Lua)",
    )
    temporal: list[dict[str, Any]] = Field(
        default_factory=list,
        description="Optional temporal mock turns (1-indexed by agent turn).",
    )
    is_automatic_placeholder: bool = Field(
        default=False,
        description="True when the runtime generated this mock because the author declared none.",
    )


class TaskDeclaration(BaseModel):
    """Task declaration from DSL."""

    name: str
    children: dict[str, "TaskDeclaration"] = Field(default_factory=dict)

    model_config = ConfigDict(extra="allow")


TaskDeclaration.model_rebuild()


REACTIVE_PROCEDURE_MODES = frozenset({"standard", "reactive"})
INBOX_FIELD_NAMES = frozenset({"sources", "dedupe_by", "when_nothing_matches", "conflict"})


def reactive_inbox_problem(inbox_config: dict[str, Any]) -> Optional[str]:
    """Describe what is wrong with an Inbox declaration, or None when it is valid."""
    unknown_names = sorted(str(name) for name in set(inbox_config) - INBOX_FIELD_NAMES)
    if unknown_names:
        return (
            f"Inbox has unknown field(s): {', '.join(unknown_names)}. "
            f"Allowed fields are {', '.join(sorted(INBOX_FIELD_NAMES))}."
        )
    sources = inbox_config.get("sources")
    if (
        not isinstance(sources, list)
        or not sources
        or not all(isinstance(source_name, str) and source_name for source_name in sources)
    ):
        return "Inbox requires a non-empty sources list of strings."
    dedupe_by = inbox_config.get("dedupe_by")
    if dedupe_by is not None and (not isinstance(dedupe_by, str) or not dedupe_by):
        return "Inbox dedupe_by must be the name of an event field, as a string."
    nothing_matches = inbox_config.get("when_nothing_matches", "archive")
    if nothing_matches not in ("archive", "drop"):
        return 'Inbox when_nothing_matches must be "archive" or "drop".'
    if inbox_config.get("conflict", "all") not in ("all", "first"):
        return 'Inbox conflict must be "all" or "first".'
    return None


OUTBOX_EVENT_SOURCE = "outbox"
SEND_DENIED_EVENT_KIND = "send_denied"


class ProcedureRegistry(BaseModel):
    """Collects all declarations from a .tac file."""

    model_config = {"arbitrary_types_allowed": True}

    # Metadata
    description: Optional[str] = None

    # Declarations
    input_schema: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] = Field(default_factory=dict)
    state_schema: dict[str, Any] = Field(default_factory=dict)
    agents: dict[str, AgentDeclaration] = Field(default_factory=dict)
    models: dict[str, dict[str, Any]] = Field(default_factory=dict)  # ML models
    decisions: dict[str, Any] = Field(default_factory=dict)
    toolsets: dict[str, dict[str, Any]] = Field(default_factory=dict)
    lua_tools: dict[str, dict[str, Any]] = Field(default_factory=dict)  # Lua function tools
    hitl_points: dict[str, HITLDeclaration] = Field(default_factory=dict)
    specifications: list[SpecificationDeclaration] = Field(default_factory=list)
    dependencies: dict[str, DependencyDeclaration] = Field(default_factory=dict)
    mocks: dict[str, dict[str, Any]] = Field(default_factory=dict)  # Mock configurations
    agent_mocks: dict[str, AgentMockConfig] = Field(default_factory=dict)  # Agent mock configs
    contexts: dict[str, ContextDeclaration] = Field(default_factory=dict)
    corpora: dict[str, CorpusDeclaration] = Field(default_factory=dict)
    retrievers: dict[str, RetrieverDeclaration] = Field(default_factory=dict)
    compactors: dict[str, CompactorDeclaration] = Field(default_factory=dict)
    tasks: dict[str, TaskDeclaration] = Field(default_factory=dict)
    include_tasks: list[dict[str, Any]] = Field(default_factory=list)

    # Message history configuration (aligned with pydantic-ai)
    message_history_config: dict[str, Any] = Field(default_factory=dict)

    # Gherkin BDD Testing
    gherkin_specifications: Optional[str] = None  # Raw Gherkin text
    policy_source: Optional[str] = None
    policy_source_file_reference: Optional[str] = None
    specs_from_references: list[str] = Field(default_factory=list)  # External spec file paths
    custom_steps: dict[str, Any] = Field(default_factory=dict)  # step_text -> lua_function
    evaluation_config: dict[str, Any] = Field(default_factory=dict)  # runs, parallel, etc.

    # Pydantic Evals Integration
    pydantic_evaluations: Optional[Dict[str, Any]] = None  # Pydantic Evals configuration

    # Prompts
    prompts: dict[str, str] = Field(default_factory=dict)
    return_prompt: Optional[str] = None
    error_prompt: Optional[str] = None
    status_prompt: Optional[str] = None

    # Execution settings
    async_enabled: bool = False
    max_depth: int = 5
    max_turns: int = 50
    default_provider: Optional[str] = None
    default_model: Optional[str] = None

    # Named procedures (for in-file sub-procedures)
    named_procedures: dict[str, dict[str, Any]] = Field(default_factory=dict)
    # Structure: {"proc_name": {"function": <lua_ref>, "input_schema": {...}, ...}}

    # Reactive procedures: Procedure { mode = "reactive" } plus Inbox and On.event declarations
    procedure_mode: str = "standard"
    reactive_inbox_config: dict[str, Any] = Field(default_factory=dict)
    reactive_event_rules: list[dict[str, Any]] = Field(default_factory=list)
    reactive_outbox_config: dict[str, Any] = Field(default_factory=dict)
    reactive_timer_rules: list[dict[str, Any]] = Field(default_factory=list)
    reactive_silence_rules: list[dict[str, Any]] = Field(default_factory=list)

    # Script mode support (top-level input/output without explicit main procedure)
    script_mode: bool = False
    top_level_input_schema: dict[str, Any] = Field(default_factory=dict)
    top_level_output_schema: dict[str, Any] = Field(default_factory=dict)

    # Source locations for error messages (declaration_name -> (line, col))
    source_locations: dict[str, tuple[int, int]] = Field(default_factory=dict)


class ValidationMessage(BaseModel):
    """Validation error or warning message."""

    level: str  # "error" or "warning"
    message: str
    location: Optional[tuple[int, int]] = None
    declaration: Optional[str] = None


class ValidationResult(BaseModel):
    """Result of validation."""

    valid: bool
    errors: list[ValidationMessage] = Field(default_factory=list)
    warnings: list[ValidationMessage] = Field(default_factory=list)
    registry: Optional["ProcedureRegistry"] = None


class RegistryBuilder:
    """Builds ProcedureRegistry from DSL function calls."""

    def __init__(self):
        self.registry = ProcedureRegistry()
        self.validation_messages: list[ValidationMessage] = []

    def register_input_schema(self, schema: dict) -> None:
        """Register input schema declaration."""
        self.registry.input_schema = schema

    def register_output_schema(self, schema: dict) -> None:
        """Register output schema declaration."""
        self.registry.output_schema = schema

    def register_state_schema(self, schema: dict) -> None:
        """Register state schema declaration."""
        self.registry.state_schema = schema

    def register_agent(
        self,
        name: str,
        config: dict,
        output_schema: Optional[dict] = None,
    ) -> None:
        """Register an agent declaration."""
        agent_config = dict(config)
        agent_config["name"] = name

        # Add output_schema to config if provided
        if output_schema:
            # Convert output_schema dict to AgentOutputSchema
            output_field_declarations: dict[str, OutputFieldDeclaration] = {}
            for field_name, field_definition in output_schema.items():
                # Add the field name to the config (required by OutputFieldDeclaration)
                field_definition_with_name = dict(field_definition)
                field_definition_with_name["name"] = field_name
                output_field_declarations[field_name] = OutputFieldDeclaration(
                    **field_definition_with_name
                )
            agent_config["output"] = AgentOutputSchema(fields=output_field_declarations)

        # Apply defaults
        if "provider" not in agent_config and self.registry.default_provider:
            agent_config["provider"] = self.registry.default_provider
        if "model" not in agent_config and self.registry.default_model:
            agent_config["model"] = self.registry.default_model
        try:
            self.registry.agents[name] = AgentDeclaration(**agent_config)
        except ValidationError as exception:
            self._add_error(f"Invalid agent '{name}': {exception}")

    def register_model(self, name: str, config: dict) -> None:
        """Register a model declaration."""
        config["name"] = name
        self.registry.models[name] = config

    def register_decision(self, name: str, decision_declaration: Any) -> None:
        self.registry.decisions[name] = decision_declaration

    def register_hitl(self, name: str, config: dict) -> None:
        """Register a HITL interaction point."""
        config["name"] = name
        try:
            self.registry.hitl_points[name] = HITLDeclaration(**config)
        except ValidationError as exception:
            self._add_error(f"Invalid HITL point '{name}': {exception}")

    def register_dependency(self, name: str, config: dict) -> None:
        """Register a dependency declaration."""
        # The config dict contains the type and all other configuration
        dependency_declaration = {
            "name": name,
            "type": config.get("type"),
            "config": config,  # Store the entire config dict
        }
        try:
            self.registry.dependencies[name] = DependencyDeclaration(**dependency_declaration)
        except ValidationError as exception:
            self._add_error(f"Invalid dependency '{name}': {exception}")

    def register_prompt(self, name: str, content: str) -> None:
        """Register a prompt template."""
        self.registry.prompts[name] = content

    def register_toolset(self, name: str, config: dict) -> None:
        """Register a toolset definition from DSL."""
        self.registry.toolsets[name] = config

    def register_tool(self, name: str, config: dict, lua_handler: Any) -> None:
        """Register an individual Lua tool declaration.

        Args:
            name: Tool name
            config: Dict with description, input, output schemas, and source info
            lua_handler: Lupa function reference (or placeholder for external sources)
        """
        tool_definition = {
            "description": config.get("description", ""),
            "input": config.get("input", {}),  # Changed from parameters
            "output": config.get("output", {}),  # New: output schema
            "handler": lua_handler,
        }

        # If this tool references an external source, store that info
        if "source" in config:
            tool_definition["source"] = config["source"]

        self.registry.lua_tools[name] = tool_definition

    def register_mock(self, tool_name: str, config: dict) -> None:
        """Register a mock configuration for a tool.

        Args:
            tool_name: Name of the tool to mock
            config: Mock configuration (output, temporal, conditional_mocks, error)
        """
        self.registry.mocks[tool_name] = config

    def register_agent_mock(self, agent_name: str, config: dict) -> None:
        """Register a mock configuration for an agent.

        Args:
            agent_name: Name of the agent to mock
            config: Mock configuration with tool_calls and message
        """
        try:
            self.registry.agent_mocks[agent_name] = AgentMockConfig(**config)
        except Exception as exception:
            self._add_error(f"Invalid agent mock config for '{agent_name}': {exception}")

    def register_context(self, name: str, config: dict) -> None:
        """Register a context declaration."""
        context_config = dict(config)
        context_config["name"] = name
        try:
            self.registry.contexts[name] = ContextDeclaration(**context_config)
        except ValidationError as exception:
            self._add_error(f"Invalid context '{name}': {exception}")

    def register_corpus(self, name: str, config: dict) -> None:
        """Register a corpus declaration."""
        corpus_config = dict(config)
        if "root" in corpus_config and "corpus_root" not in corpus_config:
            corpus_config["corpus_root"] = corpus_config.pop("root")
        try:
            self.registry.corpora[name] = CorpusDeclaration(name=name, config=corpus_config)
        except ValidationError as exception:
            self._add_error(f"Invalid corpus '{name}': {exception}")

    def register_retriever(self, name: str, config: dict) -> None:
        """Register a retriever declaration."""
        retriever_config = dict(config)
        if "retriever_id" not in retriever_config:
            candidate = retriever_config.get("retriever_type")
            if candidate is not None:
                retriever_config["retriever_id"] = candidate
        if isinstance(retriever_config.get("configuration"), dict):
            pipeline = retriever_config["configuration"].get("pipeline", {}) or {}
            if isinstance(pipeline, dict) and isinstance(pipeline.get("query"), dict):
                query_config = pipeline.get("query") or {}
                for key in (
                    "limit",
                    "offset",
                    "maximum_total_characters",
                    "maximum_items_per_source",
                    "max_items_per_source",
                    "include_metadata",
                    "metadata_fields",
                    "join_with",
                ):
                    if key in query_config and key not in retriever_config:
                        retriever_config[key] = query_config.get(key)
        corpus_name = retriever_config.pop("corpus", None)
        try:
            self.registry.retrievers[name] = RetrieverDeclaration(
                name=name,
                corpus=corpus_name,
                config=retriever_config,
            )
        except ValidationError as exception:
            self._add_error(f"Invalid retriever '{name}': {exception}")

    def register_task(
        self,
        name: str,
        task_config: Optional[dict] = None,
        parent: Optional[str] = None,
    ) -> None:
        """Register a task declaration (optionally nested under a parent task)."""
        if not name:
            self._add_error("Task name is required.")
            return

        if ":" in name:
            self._add_error(f"Task name '{name}' may not contain ':'")
            return

        task_payload = dict(task_config or {})
        task_payload["name"] = name

        try:
            task = TaskDeclaration(**task_payload)
        except ValidationError as exception:
            self._add_error(f"Invalid task '{name}': {exception}")
            return

        if parent is None:
            if name in self.registry.tasks:
                self._add_error(f"Duplicate task '{name}'")
                return
            self.registry.tasks[name] = task
            return

        parent_task = self._find_task(parent)
        if parent_task is None:
            self._add_error(f"Parent task '{parent}' not found for '{name}'")
            return

        if name in parent_task.children:
            self._add_error(f"Duplicate task '{parent}:{name}'")
            return

        parent_task.children[name] = task

    def register_include_tasks(self, path: str, namespace: Optional[str] = None) -> None:
        """Register an IncludeTasks directive for static task discovery."""
        payload = {"path": path}
        if namespace:
            payload["namespace"] = namespace
        self.registry.include_tasks.append(payload)

    def _find_task(self, name: str) -> Optional[TaskDeclaration]:
        if name in self.registry.tasks:
            return self.registry.tasks[name]
        return None

    def register_compactor(self, name: str, config: dict) -> None:
        """Register a compactor declaration."""
        compactor_config = dict(config)
        try:
            self.registry.compactors[name] = CompactorDeclaration(
                name=name,
                config=compactor_config,
            )
        except ValidationError as exception:
            self._add_error(f"Invalid compactor '{name}': {exception}")

    def register_specification(self, name: str, scenarios: list) -> None:
        """Register a BDD specification."""
        try:
            spec = SpecificationDeclaration(
                name=name, scenarios=[ScenarioDeclaration(**s) for s in scenarios]
            )
            self.registry.specifications.append(spec)
        except ValidationError as exception:
            self._add_error(f"Invalid specification '{name}': {exception}")

    def register_named_procedure(
        self,
        name: str,
        lua_function: Any,
        input_schema: dict[str, Any],
        output_schema: dict[str, Any],
        state_schema: dict[str, Any],
    ) -> None:
        """
        Register a named procedure for in-file calling.

        Args:
            name: Procedure name
            lua_function: Lua function reference
            input_schema: Input validation schema
            output_schema: Output validation schema
            state_schema: State initialization schema
        """
        self.registry.named_procedures[name] = {
            "function": lua_function,
            "input_schema": input_schema,
            "output_schema": output_schema,
            "state_schema": state_schema,
        }

        # If this is the main entry point, also populate the top-level schemas so
        # runtime output validation and tooling use a single canonical `output`.
        if name == "main":
            self.registry.input_schema = input_schema
            self.registry.output_schema = output_schema
            self.registry.state_schema = state_schema

    def register_procedure_mode(self, mode: str) -> None:
        """Record whether the main procedure is standard or reactive."""
        if mode not in REACTIVE_PROCEDURE_MODES:
            self._add_error(
                f"Procedure mode '{mode}' is not supported. Use mode = \"reactive\" or omit mode."
            )
            return
        self.registry.procedure_mode = mode

    def register_reactive_inbox(self, inbox_config: dict[str, Any]) -> None:
        """Register the single Inbox declaration of a reactive procedure."""
        if self.registry.reactive_inbox_config:
            self._add_error("A reactive procedure has exactly one Inbox declaration.")
            return
        inbox_problem = reactive_inbox_problem(inbox_config)
        if inbox_problem:
            self._add_error(inbox_problem)
            return
        self.registry.reactive_inbox_config = inbox_config

    def register_reactive_outbox(self, outbox_config: dict[str, Any]) -> None:
        """Register the single Outbox declaration of a reactive procedure."""
        from tactus.reactive.duration_text import parse_duration_seconds

        if self.registry.reactive_outbox_config:
            self._add_error("A reactive procedure has exactly one Outbox declaration.")
            return
        channels = outbox_config.get("channels")
        if not isinstance(channels, dict) or not channels:
            self._add_error("Outbox requires a non-empty channels table.")
            return
        for channel_name, channel_settings in channels.items():
            channel_pace = (
                channel_settings.get("pace") if isinstance(channel_settings, dict) else None
            )
            if channel_pace is None:
                continue
            try:
                parse_duration_seconds(channel_pace)
            except ValueError as pace_error:
                self._add_error(f"Outbox channel '{channel_name}' pace: {pace_error}")
                return
        self.registry.reactive_outbox_config = outbox_config

    def register_reactive_event_rule(self, rule: dict[str, Any]) -> None:
        """Register one On.event rule, preserving declaration order."""
        existing_rule_names = {
            existing_rule["name"] for existing_rule in self.registry.reactive_event_rules
        }
        if rule["name"] in existing_rule_names:
            self._add_error(f"On.event rule name '{rule['name']}' is declared more than once.")
            return
        self.registry.reactive_event_rules.append(rule)

    def register_reactive_timer_rule(self, rule: dict[str, Any]) -> None:
        """Register one On.timer rule after checking its schedule fields."""
        from tactus.reactive.timer_schedule import describe_timer_configuration_problems

        if rule["name"] in {existing["name"] for existing in self.registry.reactive_timer_rules}:
            self._add_error(f"On.timer rule name '{rule['name']}' is declared more than once.")
            return
        for problem in describe_timer_configuration_problems(rule["configuration"]):
            self._add_error(f"On.timer \"{rule['name']}\": {problem}")
        self.registry.reactive_timer_rules.append(rule)

    def register_reactive_silence_rule(self, rule: dict[str, Any]) -> None:
        """Register one On.silence rule after checking its window fields."""
        from tactus.reactive.timer_schedule import describe_silence_configuration_problems

        if rule["name"] in {existing["name"] for existing in self.registry.reactive_silence_rules}:
            self._add_error(f"On.silence rule name '{rule['name']}' is declared more than once.")
            return
        for problem in describe_silence_configuration_problems(
            {"source": rule["source"], "after": rule["after"]}
        ):
            self._add_error(f"On.silence \"{rule['name']}\": {problem}")
        self.registry.reactive_silence_rules.append(rule)

    def register_top_level_input(self, schema: dict) -> None:
        """Register top-level input schema for script mode."""
        self.registry.top_level_input_schema = schema
        self.registry.script_mode = True

    def register_top_level_output(self, schema: dict) -> None:
        """Register top-level output schema for script mode."""
        self.registry.top_level_output_schema = schema
        self.registry.script_mode = True

    def set_default_provider(self, provider: str) -> None:
        """Set default provider for agents."""
        self.registry.default_provider = provider

    def set_default_model(self, model: str) -> None:
        """Set default model for agents."""
        self.registry.default_model = model

    def set_return_prompt(self, prompt: str) -> None:
        """Set return prompt."""
        self.registry.return_prompt = prompt

    def set_error_prompt(self, prompt: str) -> None:
        """Set error prompt."""
        self.registry.error_prompt = prompt

    def set_status_prompt(self, prompt: str) -> None:
        """Set status prompt."""
        self.registry.status_prompt = prompt

    def set_async(self, enabled: bool) -> None:
        """Set async execution flag."""
        self.registry.async_enabled = enabled

    def set_max_depth(self, depth: int) -> None:
        """Set maximum recursion depth."""
        self.registry.max_depth = depth

    def set_max_turns(self, turns: int) -> None:
        """Set maximum turns."""
        self.registry.max_turns = turns

    def register_specifications(self, gherkin_text: str) -> None:
        """Register Gherkin BDD specifications."""
        self.registry.gherkin_specifications = gherkin_text

    def register_policy(self, policy_source: Any) -> None:
        if isinstance(policy_source, dict) and isinstance(policy_source.get("from"), str):
            if self._policy_already_declared():
                return
            self.registry.policy_source_file_reference = policy_source["from"]
            return
        if not isinstance(policy_source, str):
            self._add_error(
                "Policy expects Dogwood source text in a Lua long string, such as "
                'Policy([[ ... ]]), or a file reference, such as Policy { from = "policy.dw" }'
            )
            return
        if self._policy_already_declared():
            return
        self.registry.policy_source = policy_source

    def _policy_already_declared(self) -> bool:
        if (
            self.registry.policy_source is None
            and self.registry.policy_source_file_reference is None
        ):
            return False
        self._add_error("A procedure file can declare only one Policy block")
        return True

    def register_specs_from(self, file_path: str) -> None:
        """Register a reference to external specifications.

        Stores the path for lazy loading. Actual spec content
        is loaded during test execution, not parse time.

        Args:
            file_path: Path to .spec.tac file or module name
        """
        self.registry.specs_from_references.append(file_path)

    def register_custom_step(self, step_text: str, lua_function: Any) -> None:
        """Register a custom step definition."""
        self.registry.custom_steps[step_text] = lua_function

    def set_evaluation_config(self, config: dict) -> None:
        """Set evaluation configuration."""
        self.registry.evaluation_config = config

    def set_message_history_config(self, config: dict) -> None:
        """Set procedure-level message history configuration."""
        self.registry.message_history_config = config

    def register_evaluations(self, config: dict) -> None:
        """Register Pydantic Evals evaluation configuration."""
        self.registry.pydantic_evaluations = config

    def _add_error(self, message: str) -> None:
        """Add an error message."""
        self.validation_messages.append(ValidationMessage(level="error", message=message))

    def _add_warning(self, message: str) -> None:
        """Add a warning message."""
        self.validation_messages.append(ValidationMessage(level="warning", message=message))

    def _reactive_rule_warnings(self) -> list[ValidationMessage]:
        from tactus.reactive.rule_analysis import rule_analysis_warnings

        return [
            ValidationMessage(level="warning", message=warning_text)
            for warning_text in rule_analysis_warnings(self.registry.reactive_event_rules)
        ]

    def _reactive_declaration_errors(self) -> list[ValidationMessage]:
        reactive_errors: list[ValidationMessage] = []
        declares_reactive_parts = bool(
            self.registry.reactive_inbox_config
            or self.registry.reactive_event_rules
            or self.registry.reactive_outbox_config
            or self.registry.reactive_timer_rules
            or self.registry.reactive_silence_rules
        )
        if declares_reactive_parts and self.registry.procedure_mode != "reactive":
            reactive_errors.append(
                ValidationMessage(
                    level="error",
                    message=(
                        "Inbox, Outbox, On.event, On.timer and On.silence declarations require "
                        'Procedure { mode = "reactive" }.'
                    ),
                )
            )
        if self.registry.procedure_mode != "reactive":
            return reactive_errors
        accepted_sources = self.registry.reactive_inbox_config.get("sources")
        if not accepted_sources:
            reactive_errors.append(
                ValidationMessage(
                    level="error",
                    message="A reactive procedure requires an Inbox with a non-empty sources list.",
                )
            )
            return reactive_errors
        for reactive_rule in self.registry.reactive_event_rules:
            if (
                reactive_rule["source"] not in accepted_sources
                and reactive_rule["source"] != OUTBOX_EVENT_SOURCE
            ):
                reactive_errors.append(
                    ValidationMessage(
                        level="error",
                        message=(
                            f"On.event \"{reactive_rule['name']}\" listens to source "
                            f"'{reactive_rule['source']}', which is not in Inbox sources."
                        ),
                    )
                )
        for silence_rule in self.registry.reactive_silence_rules:
            if silence_rule["source"] not in accepted_sources:
                reactive_errors.append(
                    ValidationMessage(
                        level="error",
                        message=(
                            f"On.silence \"{silence_rule['name']}\" watches source "
                            f"'{silence_rule['source']}', which is not in Inbox sources."
                        ),
                    )
                )
        return reactive_errors

    def validate(self) -> ValidationResult:
        """Run all validations after declarations collected."""
        validation_errors: list[ValidationMessage] = []
        validation_warnings: list[ValidationMessage] = []

        # Script mode: merge top-level schemas into main procedure
        if self.registry.script_mode and "main" in self.registry.named_procedures:
            main_procedure_entry = self.registry.named_procedures["main"]
            # Merge top-level input schema if main doesn't have one
            if not main_procedure_entry["input_schema"] and self.registry.top_level_input_schema:
                main_procedure_entry["input_schema"] = self.registry.top_level_input_schema
            # Merge top-level output schema if main doesn't have one
            if not main_procedure_entry["output_schema"] and self.registry.top_level_output_schema:
                main_procedure_entry["output_schema"] = self.registry.top_level_output_schema

        # Check for multiple unnamed Procedures (all would register as "main")
        # Count how many times a procedure was registered as "main"
        main_procedure_declaration_count = sum(
            1 for name in self.registry.named_procedures.keys() if name == "main"
        )
        if main_procedure_declaration_count > 1:
            validation_errors.append(
                ValidationMessage(
                    level="error",
                    message="Multiple unnamed Procedures found. Only one unnamed Procedure is allowed as the main entry point. Use named Procedures (e.g., helper = Procedure {...}) for additional procedures.",
                )
            )

        validation_errors.extend(self._reactive_declaration_errors())
        validation_warnings.extend(self._reactive_rule_warnings())

        # Note: With immediate agent creation, Procedures are optional.
        # Top-level code can execute directly without being wrapped in a Procedure.

        # Agent validation
        allowed_model_prefixes = ("openai", "anthropic", "bedrock", "gemini", "ollama")
        for agent_declaration in self.registry.agents.values():
            # Check if agent has provider or if there's a default
            if agent_declaration.provider or self.registry.default_provider:
                continue

            # Allow provider to be implicit when model is in "provider/model" (LiteLLM) or
            # "provider:model" form.
            model = agent_declaration.model
            model_name = None
            if isinstance(model, str):
                model_name = model
            elif isinstance(model, dict):
                model_name = model.get("name")

            if isinstance(model_name, str):
                if "/" in model_name:
                    prefix = model_name.split("/", 1)[0]
                    if prefix in allowed_model_prefixes:
                        continue
                if ":" in model_name:
                    prefix = model_name.split(":", 1)[0]
                    if prefix in allowed_model_prefixes:
                        continue

            if not agent_declaration.provider and not self.registry.default_provider:
                validation_errors.append(
                    ValidationMessage(
                        level="error",
                        message=f"Agent '{agent_declaration.name}' missing provider",
                        declaration=agent_declaration.name,
                    )
                )

        if self.registry.policy_source is not None:
            from tactus.policy.policy_source_checks import policy_syntax_error_messages

            for policy_syntax_error_message in policy_syntax_error_messages(
                self.registry.policy_source
            ):
                validation_errors.append(
                    ValidationMessage(level="error", message=policy_syntax_error_message)
                )

        # Warnings for missing specifications
        has_specifications = (
            self.registry.specifications
            or self.registry.gherkin_specifications
            or self.registry.specs_from_references
        )
        if not has_specifications:
            validation_warnings.append(
                ValidationMessage(
                    level="warning",
                    message='No specifications defined - consider adding BDD tests using Specification([[...]]) or Specification { from = "path" }',
                )
            )

        # Add any errors from registration
        validation_errors.extend(
            [message for message in self.validation_messages if message.level == "error"]
        )
        validation_warnings.extend(
            [message for message in self.validation_messages if message.level == "warning"]
        )

        return ValidationResult(
            valid=len(validation_errors) == 0,
            errors=validation_errors,
            warnings=validation_warnings,
            registry=self.registry if len(validation_errors) == 0 else None,
        )
