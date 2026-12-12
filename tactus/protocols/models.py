"""
Core Pydantic models used across Tactus protocols.
"""

from typing import Any, Dict, List, Optional
from enum import Enum
from pydantic import BaseModel, Field, model_validator
from datetime import datetime, timezone


def utc_now() -> datetime:
    """Return current UTC time as a timezone-aware datetime."""
    return datetime.now(timezone.utc)


class SourceLocation(BaseModel):
    """Source code location for a checkpoint."""

    file: str = Field(..., description="Absolute path to .tac file")
    line: int = Field(..., description="Line number (1-indexed)")
    function: Optional[str] = Field(None, description="Function/procedure name")
    code_context: Optional[str] = Field(None, description="3 lines of surrounding code")

    model_config = {"arbitrary_types_allowed": True}


class CheckpointEntry(BaseModel):
    """A single checkpoint entry in the execution log (position-based)."""

    position: int = Field(..., description="Checkpoint position (0, 1, 2, ...)")
    type: str = Field(
        ...,
        description="Checkpoint type: agent_turn, model_predict, procedure_call, hitl_approval, explicit_checkpoint",
    )
    result: Any = Field(..., description="Result value from the checkpointed operation")
    timestamp: datetime = Field(..., description="When checkpoint was created")
    duration_ms: Optional[float] = Field(None, description="Operation duration in milliseconds")
    input_hash: Optional[str] = Field(None, description="Hash of inputs for determinism checking")
    run_id: Optional[str] = Field(
        None, description="Unique identifier for the run that created this checkpoint"
    )

    # NEW: Debugging/tracing fields
    source_location: Optional[SourceLocation] = Field(
        None, description="Source code location where checkpoint was created"
    )
    captured_vars: Optional[Dict[str, Any]] = Field(
        None, description="State snapshot at checkpoint"
    )

    model_config = {"arbitrary_types_allowed": True}


class ProcedureMetadata(BaseModel):
    """Complete metadata for a procedure run (position-based execution log)."""

    procedure_id: str = Field(..., description="Unique procedure identifier")
    execution_log: list[CheckpointEntry] = Field(
        default_factory=list,
        description="Position-based execution log (ordered list of checkpoints)",
    )
    replay_index: int = Field(
        default=0, description="Current replay position (next checkpoint to execute)"
    )
    state: Dict[str, Any] = Field(default_factory=dict, description="Mutable state dictionary")
    lua_state: Dict[str, Any] = Field(
        default_factory=dict, description="Lua-specific state (preserved across execution)"
    )
    agent_histories: Dict[str, List[Dict[str, Any]]] = Field(
        default_factory=dict,
        description="Saved conversation history per agent, kept between short runs of one session",
    )
    status: str = Field(
        default="RUNNING",
        description=(
            "Current procedure status (RUNNING, WAITING_FOR_HUMAN, WAITING_FOR_CHILDREN, "
            "WAITING_FOR_TIME, COMPLETED, FAILED)"
        ),
    )
    waiting_on_message_id: Optional[str] = Field(
        default=None, description="Message ID if procedure is waiting for human response"
    )
    paused_procedure_source: Dict[str, str] = Field(
        default_factory=dict,
        description=(
            "For a paused short run whose host loads procedures itself: the procedure id, "
            "version label and source hash the run started on"
        ),
    )

    model_config = {"arbitrary_types_allowed": True}


class HITLResponse(BaseModel):
    """Response from a human interaction."""

    value: Any = Field(..., description="The response value from the human")
    responded_at: datetime = Field(..., description="When the human responded")
    timed_out: bool = Field(default=False, description="Whether the response timed out")

    model_config = {"arbitrary_types_allowed": True}


class HITLRequest(BaseModel):
    """Request for human interaction."""

    request_type: str = Field(
        ..., description="Type of interaction: 'approval', 'input', 'review', 'escalation'"
    )
    message: str = Field(..., description="Message to display to the human")
    timeout_seconds: Optional[int] = Field(
        default=None, description="Timeout in seconds (None = wait forever)"
    )
    default_value: Any = Field(default=None, description="Default value to return on timeout")
    options: Optional[list[Dict[str, Any]]] = Field(
        default=None, description="Options for review requests (list of {label, type} dicts)"
    )
    metadata: Dict[str, Any] = Field(
        default_factory=dict, description="Additional context and metadata"
    )

    model_config = {"arbitrary_types_allowed": True}


class LogEvent(BaseModel):
    """A log event from procedure execution."""

    event_type: str = Field(default="log", description="Event type identifier")
    level: str = Field(..., description="Log level (DEBUG, INFO, WARNING, ERROR, CRITICAL)")
    message: str = Field(..., description="Log message")
    context: Optional[Dict[str, Any]] = Field(None, description="Additional context")
    timestamp: datetime = Field(default_factory=utc_now, description="Event timestamp")
    logger_name: Optional[str] = Field(None, description="Logger name")
    procedure_id: Optional[str] = Field(None, description="Procedure identifier")

    model_config = {"arbitrary_types_allowed": True}


class AgentTurnEvent(BaseModel):
    """Event emitted when an agent turn starts or completes."""

    event_type: str = Field(default="agent_turn", description="Event type")
    agent_name: str = Field(..., description="Agent name")
    stage: str = Field(..., description="Stage: 'started' or 'completed'")
    duration_ms: Optional[float] = Field(None, description="Duration in ms (for completed stage)")
    timestamp: datetime = Field(default_factory=utc_now, description="Event timestamp")
    procedure_id: Optional[str] = Field(None, description="Procedure identifier")

    model_config = {"arbitrary_types_allowed": True}


class AgentLifecycleEvent(BaseModel):
    """Supported telemetry event for agent and provider lifecycle phases."""

    event_type: str = Field(default="agent_lifecycle", description="Event type")
    agent_name: str = Field(..., description="Agent name")
    phase: str = Field(
        ...,
        description=(
            "Lifecycle phase: agent_preparation_started, agent_preparation_completed, "
            "lm_initialization_started, lm_initialization_completed, "
            "provider_request_started, provider_first_chunk, or provider_request_completed"
        ),
    )
    request_id: Optional[str] = Field(None, description="Per-agent provider request identifier")
    prompt_context: Optional[Dict[str, Any]] = Field(
        None,
        description="Rendered provider context, included only when provider dispatch begins",
    )
    metadata: Dict[str, Any] = Field(default_factory=dict, description="Phase metadata")
    timestamp: datetime = Field(default_factory=utc_now, description="Event timestamp")
    procedure_id: Optional[str] = Field(None, description="Procedure identifier")

    model_config = {"arbitrary_types_allowed": True}

    @property
    def message(self) -> str:
        """Human-readable compatibility text for generic log handlers."""
        return f"Agent {self.agent_name}: {self.phase}"


class AgentStreamChunkEvent(BaseModel):
    """Event emitted for each chunk of streamed agent response."""

    event_type: str = Field(default="agent_stream_chunk", description="Event type")
    agent_name: str = Field(..., description="Agent name")
    chunk_text: str = Field(..., description="Text chunk from this update")
    accumulated_text: str = Field(..., description="Full text accumulated so far")
    timestamp: datetime = Field(default_factory=utc_now, description="Event timestamp")
    procedure_id: Optional[str] = Field(None, description="Procedure identifier")

    model_config = {"arbitrary_types_allowed": True}


class CostEvent(BaseModel):
    """Cost event for a single LLM call with comprehensive tracing data."""

    event_type: str = Field(default="cost", description="Event type")

    # Agent/Model Info
    agent_name: str = Field(..., description="Agent that made the call")
    model: str = Field(..., description="Model used")
    provider: str = Field(..., description="Provider (openai, bedrock, etc.)")

    # Token Usage (Primary Metrics)
    prompt_tokens: int = Field(..., description="Prompt tokens used")
    completion_tokens: int = Field(..., description="Completion tokens used")
    total_tokens: int = Field(..., description="Total tokens")

    # Cost Calculation (Primary Metrics)
    prompt_cost: float = Field(..., description="Cost for prompt tokens")
    completion_cost: float = Field(..., description="Cost for completion tokens")
    total_cost: float = Field(..., description="Total cost")

    # Performance Metrics (Details)
    duration_ms: Optional[float] = Field(None, description="Call duration in milliseconds")
    latency_ms: Optional[float] = Field(None, description="Time to first token (if available)")

    # Retry/Validation Metrics (Details)
    retry_count: int = Field(default=0, description="Number of retries due to validation")
    validation_errors: list[str] = Field(
        default_factory=list, description="Validation errors encountered"
    )

    # Cache Metrics (Details)
    cache_hit: bool = Field(default=False, description="Whether cache was used")
    cache_tokens: Optional[int] = Field(None, description="Cached tokens used (if available)")
    cache_cost: Optional[float] = Field(None, description="Cost saved via cache")

    # Message Metrics (Details)
    message_count: int = Field(default=0, description="Number of messages in conversation")
    new_message_count: int = Field(default=0, description="New messages from this call")

    # Request Metadata (Details)
    request_id: Optional[str] = Field(None, description="Provider request ID (if available)")
    model_version: Optional[str] = Field(None, description="Specific model version")
    temperature: Optional[float] = Field(None, description="Temperature setting used")
    max_tokens: Optional[int] = Field(None, description="Max tokens setting")

    # Timestamps
    timestamp: datetime = Field(default_factory=utc_now)
    procedure_id: Optional[str] = Field(None, description="Procedure identifier")

    # Raw tracing data (for future analysis)
    raw_tracing_data: Optional[Dict[str, Any]] = Field(
        None, description="Any additional tracing data"
    )

    # Response data (new field)
    response_data: Optional[Dict[str, Any]] = Field(
        None, description="Agent's response data (extracted from result.data)"
    )

    model_config = {"arbitrary_types_allowed": True}


class ExecutionSummaryEvent(BaseModel):
    """Summary event at the end of procedure execution."""

    event_type: str = Field(default="execution_summary", description="Event type identifier")
    result: Any = Field(..., description="Validated procedure result")
    final_state: Dict[str, Any] = Field(default_factory=dict, description="Final state dictionary")
    iterations: int = Field(default=0, description="Number of iterations executed")
    tools_used: list[str] = Field(default_factory=list, description="List of tool names used")
    timestamp: datetime = Field(default_factory=utc_now, description="Event timestamp")
    procedure_id: Optional[str] = Field(None, description="Procedure identifier")

    # Cost tracking
    total_cost: float = Field(default=0.0, description="Total LLM cost")
    total_tokens: int = Field(default=0, description="Total tokens used")
    cost_breakdown: list[Any] = Field(default_factory=list, description="Per-call cost details")

    # Checkpoint tracking
    checkpoint_count: int = Field(default=0, description="Total number of checkpoints")
    checkpoint_types: Dict[str, int] = Field(
        default_factory=dict, description="Checkpoint count by type"
    )
    checkpoint_duration_ms: Optional[float] = Field(None, description="Total checkpoint duration")

    # Exit code and error information
    exit_code: Optional[int] = Field(
        default=0, description="Exit code (0 for success, non-zero for error)"
    )
    error_message: Optional[str] = Field(
        default=None, description="Error message if execution failed"
    )
    error_type: Optional[str] = Field(
        default=None, description="Error type/class name if execution failed"
    )
    traceback: Optional[str] = Field(default=None, description="Full traceback if execution failed")

    model_config = {"arbitrary_types_allowed": True}


class ToolCallStartedEvent(BaseModel):
    """Event emitted immediately before a tool starts executing.

    Allows the UI to show an in-progress tool call component while the tool runs.
    A matching ToolCallEvent (with tool_result) will follow when execution completes.
    """

    event_type: str = Field(default="tool_call_started", description="Event type")
    agent_name: str = Field(..., description="Agent that called the tool")
    tool_name: str = Field(..., description="Name of the tool being called")
    tool_args: Dict[str, Any] = Field(
        default_factory=dict, description="Arguments passed to the tool"
    )
    timestamp: datetime = Field(default_factory=utc_now, description="Event timestamp")
    procedure_id: Optional[str] = Field(None, description="Procedure identifier")

    model_config = {"arbitrary_types_allowed": True}


class ToolCallEvent(BaseModel):
    """Event emitted when a tool is called by an agent."""

    event_type: str = Field(default="tool_call", description="Event type")
    agent_name: str = Field(..., description="Agent that called the tool")
    tool_name: str = Field(..., description="Name of the tool called")
    tool_args: Dict[str, Any] = Field(
        default_factory=dict, description="Arguments passed to the tool"
    )
    tool_result: Any = Field(None, description="Result returned by the tool")
    duration_ms: Optional[float] = Field(
        None, description="Tool execution duration in milliseconds"
    )
    timestamp: datetime = Field(default_factory=utc_now, description="Event timestamp")
    procedure_id: Optional[str] = Field(None, description="Procedure identifier")

    model_config = {"arbitrary_types_allowed": True}


class PolicyLayerDecision(BaseModel):
    """One policy layer's verdict on an action, as part of a policy decision."""

    layer: str = Field(..., description="Policy layer: operator or author")
    verdict: str = Field(..., description="allow or deny")
    deciding_rules: list[str] = Field(
        default_factory=list, description="Identifiers of the rules that decided"
    )
    reason: str = Field(default="", description="Why, when no rule decided")


class PolicyDecisionEvent(BaseModel):
    """Event emitted for every policy decision on an action an agent asked to take."""

    event_type: str = Field(default="policy.decision", description="Event type")
    layer: str = Field(
        ..., description="Policy layers that decided, comma separated: operator, author"
    )
    action_group: str = Field(..., description="Action group, such as Tool")
    action_name: str = Field(..., description="Action name, such as the tool name")
    agent_name: str = Field(..., description="Agent that asked for the action")
    verdict: str = Field(..., description="allow or deny")
    deciding_rules: list[str] = Field(
        default_factory=list, description="Identifiers of the rules that decided"
    )
    reason: str = Field(default="", description="Why, when no rule decided")
    layer_decisions: list[PolicyLayerDecision] = Field(
        default_factory=list, description="Each present layer's own verdict"
    )
    message: str = Field(default="", description="Human-readable summary")
    timestamp: datetime = Field(default_factory=utc_now, description="Event timestamp")
    procedure_id: Optional[str] = Field(None, description="Procedure identifier")

    model_config = {"arbitrary_types_allowed": True}


class PolicyHistoryEvent(BaseModel):
    """Event emitted when the outcome of an allowed action is added to policy history."""

    event_type: str = Field(default="policy.history", description="Event type")
    kind: str = Field(..., description="response or error")
    action_group: str = Field(..., description="Action group, such as Tool")
    action_name: str = Field(..., description="Action name, such as the tool name")
    agent_name: str = Field(..., description="Agent that took the action")
    message: str = Field(default="", description="Human-readable summary")
    timestamp: datetime = Field(default_factory=utc_now, description="Event timestamp")
    procedure_id: Optional[str] = Field(None, description="Procedure identifier")

    model_config = {"arbitrary_types_allowed": True}


class SystemAlertEvent(BaseModel):
    """Event emitted for non-blocking system alerts."""

    event_type: str = Field(default="system_alert", description="Event type")
    level: str = Field(..., description="Alert level: info, warning, error, critical")
    message: str = Field(..., description="Alert message")
    source: Optional[str] = Field(default=None, description="Alert source identifier")
    context: Optional[Dict[str, Any]] = Field(default=None, description="Structured context data")
    timestamp: datetime = Field(default_factory=utc_now, description="Event timestamp")
    procedure_id: Optional[str] = Field(None, description="Procedure identifier")

    model_config = {"arbitrary_types_allowed": True}


class CheckpointCreatedEvent(BaseModel):
    """Event emitted when a checkpoint is created during execution."""

    event_type: str = Field(default="checkpoint_created", description="Event type")
    checkpoint_position: int = Field(..., description="Checkpoint position (0, 1, 2, ...)")
    checkpoint_type: str = Field(
        ..., description="Checkpoint type (agent_turn, model_predict, etc.)"
    )
    duration_ms: Optional[float] = Field(None, description="Operation duration in milliseconds")
    source_location: Optional[SourceLocation] = Field(None, description="Source code location")
    timestamp: datetime = Field(default_factory=utc_now, description="Event timestamp")
    procedure_id: Optional[str] = Field(None, description="Procedure identifier")

    model_config = {"arbitrary_types_allowed": True}


class MessageClassification(str, Enum):
    """Classification for chat visibility and interaction semantics."""

    INTERNAL = "INTERNAL"
    CHAT = "CHAT"
    CHAT_ASSISTANT = "CHAT_ASSISTANT"
    NOTIFICATION = "NOTIFICATION"
    ALERT_INFO = "ALERT_INFO"
    ALERT_WARNING = "ALERT_WARNING"
    ALERT_ERROR = "ALERT_ERROR"
    ALERT_CRITICAL = "ALERT_CRITICAL"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    PENDING_INPUT = "PENDING_INPUT"
    PENDING_REVIEW = "PENDING_REVIEW"
    RESPONSE = "RESPONSE"
    TIMED_OUT = "TIMED_OUT"
    CANCELLED = "CANCELLED"


class ChatMessage(BaseModel):
    """A message in a chat session."""

    role: str = Field(..., description="Message role: USER, ASSISTANT, SYSTEM, TOOL")
    content: str = Field(..., description="Message content")
    message_type: str = Field(default="MESSAGE", description="Type of message")
    tool_name: Optional[str] = Field(
        default=None, description="Tool name if this is a tool message"
    )
    tool_parameters: Optional[Dict[str, Any]] = Field(
        default=None, description="Tool call parameters"
    )
    tool_response: Optional[Dict[str, Any]] = Field(default=None, description="Tool response data")
    parent_message_id: Optional[str] = Field(
        default=None, description="Parent message ID for threading"
    )
    human_interaction: Optional[str] = Field(
        default=None, description="Human interaction type (PENDING_APPROVAL, RESPONSE, etc.)"
    )
    classification: Optional[MessageClassification] = Field(
        default=None,
        description="Classification for visibility/behavior (INTERNAL, CHAT, PENDING_*, etc.)",
    )
    metadata: Optional[Dict[str, Any]] = Field(
        default=None, description="Additional message metadata"
    )

    @classmethod
    def _normalize_classification(cls, value: Any) -> Optional[MessageClassification]:
        if value is None:
            return None
        if isinstance(value, MessageClassification):
            return value
        if isinstance(value, str):
            upper = value.upper()
            if upper in MessageClassification.__members__:
                return MessageClassification[upper]

            legacy_map = {
                "approval": MessageClassification.PENDING_APPROVAL,
                "input": MessageClassification.PENDING_INPUT,
                "review": MessageClassification.PENDING_REVIEW,
                "escalation": MessageClassification.PENDING_REVIEW,
                "notification": MessageClassification.NOTIFICATION,
                "pending_approval": MessageClassification.PENDING_APPROVAL,
                "pending_input": MessageClassification.PENDING_INPUT,
                "pending_review": MessageClassification.PENDING_REVIEW,
                "response": MessageClassification.RESPONSE,
                "timed_out": MessageClassification.TIMED_OUT,
                "cancelled": MessageClassification.CANCELLED,
            }
            return legacy_map.get(value.lower())
        return None

    @classmethod
    def _default_classification_from_role(
        cls, role: Optional[str]
    ) -> Optional[MessageClassification]:
        if not role:
            return None
        role_upper = role.upper()
        if role_upper == "USER":
            return MessageClassification.CHAT
        if role_upper == "ASSISTANT":
            return MessageClassification.CHAT_ASSISTANT
        if role_upper == "SYSTEM":
            return MessageClassification.NOTIFICATION
        if role_upper == "TOOL":
            return MessageClassification.INTERNAL
        return None

    @classmethod
    def _normalize_fields(cls, values: Dict[str, Any]) -> Dict[str, Any]:
        classification = cls._normalize_classification(values.get("classification"))
        if classification is None:
            classification = cls._normalize_classification(values.get("human_interaction"))
        if classification is None:
            classification = cls._default_classification_from_role(values.get("role"))

        values["classification"] = classification
        if values.get("human_interaction") is None and classification is not None:
            values["human_interaction"] = classification.value
        return values

    @model_validator(mode="before")
    @classmethod
    def _apply_classification_defaults(cls, values: Any) -> Any:
        if isinstance(values, dict):
            return cls._normalize_fields(dict(values))
        return values

    model_config = {"arbitrary_types_allowed": True}


class Breakpoint(BaseModel):
    """A breakpoint set by the user for debugging."""

    breakpoint_id: str = Field(..., description="Unique breakpoint identifier")
    file: str = Field(..., description="File path where breakpoint is set")
    line: int = Field(..., description="Line number (1-indexed)")
    condition: Optional[str] = Field(None, description="Python expression to evaluate")
    enabled: bool = Field(default=True, description="Whether breakpoint is active")
    hit_count: int = Field(default=0, description="Number of times breakpoint has been hit")

    model_config = {"arbitrary_types_allowed": True}


class ExecutionRun(BaseModel):
    """A complete procedure execution with tracing data."""

    run_id: str = Field(..., description="Unique run identifier")
    procedure_name: str = Field(..., description="Name of the procedure")
    file_path: str = Field(..., description="Path to the .tac file")
    start_time: datetime = Field(..., description="When execution started")
    end_time: Optional[datetime] = Field(None, description="When execution completed")
    status: str = Field(..., description="RUNNING, PAUSED, COMPLETED, FAILED")
    execution_log: list[CheckpointEntry] = Field(
        default_factory=list, description="All checkpoints from this run"
    )
    final_state: Dict[str, Any] = Field(default_factory=dict, description="Final state dictionary")
    breakpoints: list[Breakpoint] = Field(
        default_factory=list, description="Breakpoints for this run"
    )
    procedure_id: Optional[str] = Field(
        default=None,
        description="Storage key of the procedure this run saved its steps under",
    )
    task_name: Optional[str] = Field(default=None, description="Task the run was started with")
    inputs: Dict[str, Any] = Field(
        default_factory=dict, description="Parsed input values the run was started with"
    )
    input_hash: Optional[str] = Field(
        default=None, description="Hash of the task and inputs, compared before a run resumes"
    )
    source_hash: Optional[str] = Field(
        default=None, description="Hash of the .tac source, compared before a run resumes"
    )
    run_options: Dict[str, Any] = Field(
        default_factory=dict,
        description="Mode flags the run was started with (such as sandbox), reused on resume",
    )
    result: Any = Field(default=None, description="Result the run returned, once it completed")
    error: Optional[str] = Field(default=None, description="Why the run failed")
    waiting_request: Optional[Dict[str, Any]] = Field(
        default=None,
        description="The Human request a paused run is waiting on (id, type, message)",
    )

    model_config = {"arbitrary_types_allowed": True}
