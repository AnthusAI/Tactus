# Tactus Durable Execution Design

NOTE: This document contains some older, pre-Option-A DSL snippets. For the
canonical, current syntax (including the Model primitive call pattern), see:

- `docs/model-primitive.md`
- `llms.txt`

To resume a run from the command line and for the replay rule, see
[Resuming a run](RESUMING_RUNS.md).

To run a procedure as an AWS Lambda durable function, see
[Running a Procedure as an AWS Lambda Durable Function](DURABLE_LAMBDA.md).

## Overview

Tactus provides durable execution for agentic workflows through automatic checkpointing and replay. Unlike graph-based systems that require explicit node definitions, Tactus allows developers to write natural imperative Lua code while automatically handling persistence, interruption, and resumption.

Hosts that need durable authorization and replay at the finer-grained physical
model-attempt boundary should use the supported
[`ModelAttemptAuthority`](MODEL_ATTEMPT_AUTHORITY.md) contract. Checkpoint
replay and model-attempt replay are complementary: the execution context owns
procedure positions, while the host authority owns idempotent reservation and
terminal evidence for each provider contact.

## Waiting for host-managed external children

`Procedure.await_children(request)` is the durable, host-neutral primitive for
children that were created and are monitored outside this Tactus process. Pass
at least one opaque reference with a unique nonempty `id`; any additional
reference fields are preserved for the host. `mode` defaults to `"all"` and
may be `"any"`.

```lua
local outcome = Procedure.await_children({
    children = {
        { id = "child-a", host_reference = "opaque-token-a" },
        { id = "child-b", host_reference = "opaque-token-b" },
    },
    mode = "all",
})
```

The runtime host injects a resolver that receives the normalized request and
returns `{ children = [...], complete = boolean }`. Every returned child must
have the requested `id` and a boolean `terminal`; product-specific fields such
as `status`, `result`, `error`, and `resource` remain host-defined. Tactus
computes completion from the terminal flags (`all` requires every child;
`any` requires one) and returns every current child result unchanged.

If not complete, Tactus checkpoints the normalized request and raises the
public `ProcedureWaitingForChildren` outcome. A later replay invokes the
resolver again; it does not poll, sleep, apply a timeout, cancel a child, or
retain a thread. The resolved terminal result is checkpointed and returned only
once on subsequent replay.

This is deliberately different from `Procedure.spawn()` and `Procedure.wait()`,
which are existing process-local APIs implemented with local threads. Hosts own
external child creation, authorization, persistence, polling, and scheduling
the next resume.

## Deferring to a host-scheduled continuation

`Procedure.defer(request)` creates one durable time boundary without keeping a
worker alive. The request has exactly three fields: a stable nonempty `key`, a
timezone-aware ISO-8601 `resume_at`, and a nonempty `reason` suitable for an
operator or host log.

```lua
Procedure.defer({
    key = "retry-artifact-publication",
    resume_at = "2026-08-01T14:30:00Z",
    reason = "retry transient artifact publication failure",
})
```

Before `resume_at`, the runtime returns `success = false` and
`status = "WAITING_FOR_TIME"`; it never calls `Sleep`, creates a timer, polls,
or otherwise blocks a worker. The runtime result includes the normalized
`request`, `resume_at`, `reason`, and `continuation_key`. The host owns durable
scheduling, authorization, persistence, and resumption.

On replay, the initial request remains authoritative. A conflicting key, time,
or reason fails closed. At or after the due time, `Procedure.defer` returns
`{completed = true, key = ..., resume_at = ..., reason = ...}` exactly once;
later replay returns that checkpointed result without creating another
continuation boundary.

Runnable examples (canonical syntax):

- `examples/10-feature-state.tac` (durable state)
- `examples/44-sub-procedure-composition.tac` (sub-procedures)
- `examples/90-hitl-simple.tac` (human-in-the-loop)

Run any example in deterministic mock mode:

```bash
tactus test examples/10-feature-state.tac --mock
```

## Core Principles

### Natural Control Flow

Developers write normal Lua code with if/else, loops, and function calls. No special routing syntax or graph definitions required:

```lua
-- customer_support.tactus.lua

-- Sub-procedure for handling escalations
handle_escalation = procedure "handle_escalation" {
    input = {
        issue = {type = "string", required = true},
        history = {type = "array"}
    },
    output = {
        resolution = {type = "string"}
    },
    run = function()
        Supervisor = agent "supervisor" {
            model = "claude-sonnet-4-20250514",
            system_prompt = "You are a senior support supervisor..."
        }
        Supervisor({message = input.issue})
        return {resolution = Supervisor.output}
    end
}

-- Main entry point
main = procedure "main" {
    input = {
        user_message = {type = "string", required = true}
    },
    output = {
        response = {type = "string"},
        resolved = {type = "boolean"}
    },
    state = {
        category = {type = "string"},
        escalated = {type = "boolean", default = false}
    },
    run = function()
        -- Model for ML classification
        IntentClassifier = model "intent_classifier" {
            type = "pytorch",
            path = "models/intent.pt",
            labels = {"billing", "technical", "general"}
        }

        -- Agents for LLM-powered conversation
        BillingAgent = agent "billing" {
            model = "claude-sonnet-4-20250514",
            system_prompt = "You handle billing inquiries..."
        }

        TechnicalAgent = agent "technical" {
            model = "claude-sonnet-4-20250514",
            system_prompt = "You handle technical support..."
        }

        -- Route based on ML classification
        local intent_result = IntentClassifier(input.user_message)
        local intent_out = intent_result.output or intent_result
        state.category = intent_out

        if state.category == "billing" then
            BillingAgent()
            response = BillingAgent.output
        elseif state.category == "technical" then
            TechnicalAgent()
            response = TechnicalAgent.output
        end

        state.escalated = Human.approve({message = "Escalate to supervisor?"})

        if state.escalated then
            result = handle_escalation({  -- Call sub-procedure (checkpointed)
                issue = input.user_message,
                history = BillingAgent.messages
            })
            response = result.resolution
        end

        return {response = response, resolved = true}
    end
}
```

### Automatic Checkpointing

Every agent turn, model prediction, human interaction, and tool call automatically creates a checkpoint. No explicit step definitions required for common cases:

```lua
local result = Model("classifier")({text = text})  -- Checkpoint 1 (ML inference)
local out = result.output or result
state.intent = out
Worker()                                 -- Checkpoint 2 (LLM call)
Human.approve({...})                     -- Checkpoint 3 (suspends until response)
Publisher()                              -- Checkpoint 4 (LLM call)
```

### Checkpoint-and-Replay Execution Model

Inspired by AWS Lambda Durable Functions, Tactus uses a replay-based execution model:

1. Procedure runs from the beginning
2. Completed operations return cached results (skip execution)
3. First uncompleted operation executes normally
4. State and execution log persist after each checkpoint

This model enables:
- Zero-compute suspension while waiting for human input
- Automatic resumption from exact checkpoint
- Portable execution across different environments

## Procedure Definitions

### Anatomy of a Procedure

A procedure is a callable unit with defined input, output, state, and a run function:

```lua
my_procedure = procedure "my_procedure" {
    input = {
        -- What the caller provides (read-only)
        document = {type = "string", required = true},
        max_length = {type = "number", default = 500}
    },
    output = {
        -- What the procedure returns
        summary = {type = "string", required = true},
        word_count = {type = "number"}
    },
    state = {
        -- Working data that persists across checkpoints
        chunks = {type = "array", default = {}},
        current_index = {type = "number", default = 0}
    },
    run = function()
        -- Procedure logic here
        -- Access input.document, input.max_length
        -- Read/write state.chunks, state.current_index
        -- Return output at the end
        return {summary = "...", word_count = 42}
    end
}
```

### Input, Output, and State

| Schema | Purpose | Access | Lifetime |
|--------|---------|--------|----------|
| `input` | Caller-provided data | Read-only | Set at invocation |
| `output` | Procedure result | Via `return` | Set at completion |
| `state` | Working data | Read/write | Persists across checkpoints |

### Entry Point Convention

The runtime looks for a `main` procedure as the entry point:

```lua
-- helpers.tactus.lua

helper_a = procedure "helper_a" {
    input = {...},
    output = {...},
    run = function() ... end
}

helper_b = procedure "helper_b" {
    input = {...},
    output = {...},
    run = function() ... end
}

main = procedure "main" {
    input = {...},
    output = {...},
    state = {...},
    run = function()
        -- Entry point - calls helpers as needed
        result_a = helper_a({...})
        result_b = helper_b({...})
        return {...}
    end
}
```

### Sub-Procedure Calls are Checkpointed

Calling a sub-procedure is a durable operation. The entire sub-procedure result is cached:

```lua
main = procedure "main" {
    input = {document = {type = "string"}},
    output = {result = {type = "string"}},
    state = {summaries = {type = "array", default = {}}},
    run = function()
        chunks = split(input.document, 1000)
        
        for i, chunk in ipairs(chunks) do
            result = summarize_chunk({chunk = chunk})  -- Checkpoint!
            state.summaries[i] = result.summary
        end
        
        return {result = join(state.summaries)}
    end
}
```

Execution log:
```
Position 0: summarize_chunk({chunk: "..."}) → {summary: "..."}
Position 1: summarize_chunk({chunk: "..."}) → {summary: "..."}
Position 2: summarize_chunk({chunk: "..."}) → {summary: "..."}
```

On replay, completed sub-procedure calls return cached results without re-execution.

### Script Mode (Zero-Wrapper Syntax)

For simple procedures, you can write code directly without the `Procedure {}` wrapper. The runtime automatically transforms script mode files by wrapping executable code in an implicit procedure.

**Basic example:**
```lua
input {
    name = field.string{required = true}
}

output {
    greeting = field.string{required = true}
}

local message = "Hello, " .. input.name .. "!"
return {greeting = message}
```

**With agents:**
```lua
input {
    task = field.string{required = true}
}

output {
    result = field.string{required = true}
}

local done = require("tactus.tools.done")

worker = Agent {
    provider = "openai",
    model = "gpt-4o",
    system_prompt = "Complete tasks efficiently",
    tools = {done}
}

worker({message = input.task})

if done.called() then
    return {result = "Success"}
else
    return {result = "Agent did not complete"}
end
```

**With state:**
```lua
input {
    value = field.number{required = true}
}

output {
    doubled = field.number{required = true}
}

state.original = input.value
state.result = state.original * 2

return {doubled = state.result}
```

**All durability features work identically in script mode:**
- Checkpointing at agent calls and returns
- Replay from checkpoints
- State persistence
- Error recovery
- HITL interactions

The transformation happens before execution, so the durable execution model is preserved.

### Procedure Metadata

Optional metadata for documentation and tooling:

```lua
main = procedure "main" {
    description = "Processes customer support inquiries",
    version = "1.2.0",
    author = "support-team@example.com",
    tags = {"support", "classification"},
    
    input = {...},
    output = {...},
    state = {...},
    run = function() ... end
}
```

## Checkpoint Mechanics

### Execution Log Structure

```python
{
    "procedure_id": "run_abc123",
    "execution_log": [
        {
            "position": 0,
            "name": "intent_classifier_predict",
            "type": "model_predict",
            "result": "billing",
            "timestamp": "2025-01-15T10:30:00Z",
            "duration_ms": 45
        },
        {
            "position": 1,
            "name": "billing_turn",
            "type": "agent_turn",
            "result": {"output": "...", "messages": [...]},
            "timestamp": "2025-01-15T10:30:00Z",
            "duration_ms": 1523
        },
        {
            "position": 2,
            "name": "escalation_approval",
            "type": "hitl_approval",
            "status": "completed",
            "request": {"message": "Escalate to supervisor?"},
            "result": true,
            "timestamp": "2025-01-15T10:30:02Z"
        },
        {
            "position": 3,
            "name": "handle_escalation",
            "type": "procedure_call",
            "input": {"issue": "...", "history": [...]},
            "result": {"resolution": "..."},
            "timestamp": "2025-01-15T10:30:05Z",
            "duration_ms": 3200
        }
    ],
    "state": {
        "category": "billing",
        "escalated": true
    },
    "status": "completed",
    "replay_index": 4
}
```

### Replay Behavior

On resume, the procedure replays from the beginning:

```
Position 0: intent_classifier_predict → Skip, return cached "billing"
Position 1: billing_turn              → Skip, return cached response
Position 2: escalation_approval       → Skip, return cached true
Position 3: handle_escalation         → Skip, return cached {resolution: "..."}
Position 4: (end)                     → Procedure complete
```

### What a resume checks

Before a saved run resumes, Tactus checks that the saved material is still the material being run:

- **Source.** The `.tac` text and its sidecar are hashed when the run first saves. A changed hash refuses to resume; use `--accept-changed-source`.
- **Inputs.** The inputs are hashed too. Different inputs refuse to resume a paused or unfinished run (`--accept-changed-inputs`). For a run that already finished, different inputs start a fresh run; the earlier result is not returned.
- **Saved files.** Each checkpoint file is signed with an operator key kept outside the project. A file edited outside Tactus is refused (`--accept-unverified-state`).
- **Identity.** The default run name is `cli-<file stem>-<8 hex digits of a hash of the absolute path>`, so same-named files in different folders do not share a record. Each new run also gets a run id, kept with the saved progress, and its checkpoints carry that id.

See [Upgrading](UPGRADING.md#a-resumed-run-is-checked-against-its-source-inputs-and-saved-files).

### Position-Based Checkpointing

Checkpoints are keyed by execution position, not name. This handles loops naturally:

```lua
for i, item in ipairs(items) do
    Worker({message = "Process: " .. item})  -- Same code, different positions
end
```

Execution log:
```
Position 0: worker_turn (item 1) → result
Position 1: worker_turn (item 2) → result
Position 2: worker_turn (item 3) → result
```

## State Management

### The `state` Table

The `state` table persists across checkpoints. Local variables do not:

```lua
-- ✅ Works: state persists
state.request_id = math.random(1000)
Worker()
if state.request_id > 500 then  -- request_id available on replay
    Publisher()
end

-- ❌ Breaks: local var lost on replay
local request_id = math.random(1000)
Worker()  -- Checkpoint here
if request_id > 500 then  -- request_id undefined on replay!
    Publisher()
end
```

### State Schema

Procedures declare state schema for validation and documentation:

```lua
procedure "order_fulfillment" {
    state = {
        order_id = {type = "string", required = true},
        status = {type = "string", default = "pending", 
                  enum = {"pending", "processing", "shipped", "delivered"}},
        shipping_address = {type = "table"},
        attempts = {type = "number", default = 0}
    }
}
```

Runtime validates mutations against schema, catching errors early.

## Explicit Steps (Optional)

For complex logic or semantic organization, explicit steps are available:

```lua
step("research", function()
    state.phase = "researching"
    Researcher()
    state.findings = Researcher.output
end)

step("approval", function()
    state.approved = Human.approve({
        message = "Approve findings?",
        context = state.findings
    })
end)

if state.approved then
    step("publish", function()
        Publisher({message = state.findings})
    end)
end
```

Steps provide:
- Semantic naming for logs and debugging
- Logical grouping of related operations
- Potential retry boundaries
- Better checkpoint names (`research.agent_1` vs `auto_agent_1`)

### Steps and Auto-Checkpointing Compose

Operations inside steps still auto-checkpoint independently:

```lua
step("mixed_operations", function()
    call_api()          -- Part of step checkpoint
    Worker()            -- Its OWN checkpoint (auto)
    call_another_api()  -- Part of step checkpoint
end)
```

Each `Worker()` call creates its own checkpoint regardless of step boundaries.

## Explicit Checkpoint Primitive

For cases where you want to checkpoint state without an agent/HITL operation, use the `checkpoint()` primitive:

```lua
state.expensive_result = really_expensive_computation()
checkpoint()  -- Explicitly save state here

risky_external_call()  -- If this fails, we don't redo the expensive computation
```

### When to Use Explicit Checkpoints

**After expensive pure computations:**
```lua
state.embeddings = compute_embeddings(large_document)  -- CPU-intensive
state.clusters = cluster_embeddings(state.embeddings)  -- Also expensive
checkpoint()  -- Save before proceeding

Worker({message = state.clusters})
```

**Before risky operations:**
```lua
state.prepared_data = prepare_for_upload(raw_data)
checkpoint()  -- Save preparation work

external_api.upload(state.prepared_data)  -- Might fail/timeout
```

**At logical boundaries in long computations:**
```lua
for i, batch in ipairs(batches) do
    state.results[i] = process_batch(batch)
    
    if i % 10 == 0 then
        checkpoint()  -- Periodic save every 10 batches
    end
end
```

### What Explicit Checkpoints Do NOT Do

Explicit checkpoints do **not** create a suspend point. They simply persist current state to storage. The procedure continues executing immediately.

For suspend points (waiting for external input), use HITL primitives like `Human.approve()` or `Human.input()`.

## Agent and Model Primitives

Tactus distinguishes between two types of inference primitives:

### Agents (LLM-powered, conversational)

Agents wrap an LLM runtime and support conversation history, tools, and structured output:

```lua
researcher = Agent {
  provider = "openai",
  model = "gpt-4o-mini",
  system_prompt = "You are a research assistant...",
  tools = {web_search, read_file}
}

reviewer = Agent {
  provider = "openai",
  model = "gpt-4o-mini",
  system_prompt = "You review research reports for accuracy..."
}
```

**Agent methods:**

```lua
researcher()                             -- Take a conversation turn
researcher({message = "Research X"})     -- Call with a specific message
state.report = researcher.output         -- Get last output
state.history = researcher.messages      -- Access conversation history
```

### Models (Generic ML inference)

Models wrap any ML inference - classifiers, extractors, embeddings, etc:

```lua
Model "intent_classifier" {
  type = "pytorch",
  path = "models/intent.pt",
  labels = {"billing", "technical", "general"},
  input = { text = "string" },
  output = { label = "string" }
}

Model "quote_extractor" {
  type = "http",
  endpoint = "http://ml-service:8000/extract",
  timeout = 30,
  input = { text = "string" },
  output = { quotes = "list" }
}

-- For embedding models, use an HTTP backend (or a future dedicated backend).
Model "embedder" {
  type = "http",
  endpoint = "http://ml-service:8000/embed",
  timeout = 30,
  input = { text = "string" },
  output = { vector = "list" }
}
```

**Model methods:**

```lua
local intent = Model("intent_classifier")
local intent_result = intent({text = user_message})
local intent_out = intent_result.output or intent_result
state.intent = intent_out.label or intent_out

local extractor = Model("quote_extractor")
local quotes_result = extractor({text = document})
local quotes_out = quotes_result.output or quotes_result
state.quotes = quotes_out.quotes or quotes_out

local embedder = Model("embedder")
local embedding_result = embedder({text = text})
local embedding_out = embedding_result.output or embedding_result
state.embedding = embedding_out.vector or embedding_out
```

### Supported Model Types

| Type | Description | Example Use Case |
|------|-------------|------------------|
| `registry` | Resolve a registered version/tag | Production inference from trained artifacts |
| `http` | REST endpoint | External ML services |
| `pytorch` | Local `.pt` inference | Custom PyTorch models |
| `sklearn` | Local sklearn artifact | Naive Bayes text classifier |
| `hf_sequence_classifier` | HF AutoModel sequence classifier | BERT/RoBERTa/etc. classification |
| `llm` | LLM-backed classifier/extractor | Flexible inference with cost tracking |
| `ensemble` | Combine multiple models | Majority vote / averaging |
| `ab_test` / `traffic_split` | Route traffic across arms | Online experiments |
| `mock` | Fixed value backend | Testing / demos |

### Both Auto-Checkpoint

Regardless of type, all inference operations auto-checkpoint:

```lua
researcher()                                -- Checkpoint (LLM call)
local result = Model("intent_classifier")({text = x})  -- Checkpoint (model inference)
local out = result.output or result
state.intent = out

state.quotes = Model("quote_extractor")({text = doc})  -- Checkpoint (HTTP call)
```

On replay, cached results are returned without re-running inference.

## Human-in-the-Loop (HITL)

### Approval Pattern

```lua
state.approved = Human.approve({
    message = "Deploy to production?",
    context = {
        changes = state.pending_changes,
        risk_level = state.risk_assessment
    },
    timeout = "24h",
    default_on_timeout = false
})

if state.approved then
    Deployer()
end
```

### Input Pattern

```lua
state.user_feedback = Human.input({
    prompt = "Please provide additional context:",
    input_type = "text",
    required = true
})

Analyst({message = state.user_feedback})
```

### HITL Execution Flow

1. Procedure reaches `Human.approve()` or `Human.input()`
2. Checkpoint created with `status: "waiting"`
3. Procedure suspends (zero compute cost)
4. External system receives callback URL/message ID
5. Human responds via API/UI
6. Callback triggers procedure resume
7. Replay runs, returns cached human response at checkpoint
8. Execution continues past HITL call

## Storage Backend Abstraction

### Protocol Definition

```python
from typing import Protocol

class StorageBackend(Protocol):
    async def save_checkpoint(self, procedure_id: str, data: dict) -> None:
        """Save checkpoint data for a procedure run."""
        ...
    
    async def load_checkpoint(self, procedure_id: str) -> dict | None:
        """Load checkpoint data. Returns None if not found."""
        ...
    
    async def delete_checkpoint(self, procedure_id: str) -> None:
        """Delete checkpoint data after successful completion."""
        ...
    
    async def list_checkpoints(self, 
                               status: str | None = None,
                               prefix: str | None = None) -> list[str]:
        """List procedure IDs matching criteria."""
        ...
```

### Implementations

| Environment | Implementation | Notes |
|-------------|----------------|-------|
| Local dev | `MemoryStorage` | Fast, no persistence |
| Local dev | `FileStorage` | JSON files, easy debugging |
| Local dev | `SQLiteStorage` | Single-file database |
| Production | `PostgresStorage` | Relational, ACID |
| Production | `DynamoDBStorage` | AWS serverless |
| Production | `CosmosDBStorage` | Azure serverless |
| Production | `FirestoreStorage` | GCP serverless |
| AWS Lambda | `LambdaDurableStorage` | Native integration |

### Portability

Same Tactus code runs everywhere—only storage configuration changes:

```python
# Local development
runtime = TactusRuntime(storage=FileStorage("./checkpoints"))

# Production AWS
runtime = TactusRuntime(storage=DynamoDBStorage(table="tactus-checkpoints"))

# Same procedure works in both
await runtime.execute("customer_support.tactus.lua", context)
```

## Determinism Requirements

Tactus uses checkpoint-and-replay execution. **Code between checkpoints runs from the beginning on every resume**, so it must be deterministic.

### The Problem: Replay Divergence

Non-deterministic code between checkpoints causes execution path divergence:

```lua
-- ❌ UNSAFE: Different value on each replay!
local x = math.random(100)
Worker()  -- Checkpoint
if x > 50 then  -- Condition evaluates differently on replay!
    Publisher()
end
```

This leads to:
- Checkpoints accessed in wrong order
- State corruption
- "Checkpoint not found" errors
- Difficult-to-debug inconsistencies

### Safe Patterns

**✅ Pattern 1: Wrap in Step.checkpoint**

```lua
-- Safe: random value checkpointed before use
state.x = Step.checkpoint(function()
    return math.random(100)
end)
Worker()
if state.x > 50 then
    Publisher()
end
```

**✅ Pattern 2: Use checkpoint() primitive**

```lua
-- Safe: checkpoint immediately after non-deterministic operation
state.x = math.random(100)
checkpoint()  -- Save state now
Worker()
if state.x > 50 then
    Publisher()
end
```

**✅ Pattern 3: Inside agent/model operations (auto-checkpointed)**

```lua
-- Safe: math.random() used inside an agent prompt (already checkpointed)
Worker = agent "worker" {
    model = "claude-sonnet-4",
    system_prompt = function()
        local request_id = math.random(100000)  -- Safe: inside checkpointed operation
        return "You are agent " .. request_id
    end
}
Worker()
```

### Non-Deterministic Functions

These functions trigger warnings if called outside a checkpoint:

| Function | Type | Risk Level | Why Non-Deterministic |
|----------|------|------------|----------------------|
| `math.random()` | Random | High | Different value each execution |
| `math.randomseed()` | Random | High | Seeds random generator |
| `os.time()` | Time | High | Current timestamp changes |
| `os.date()` | Time | High | Current date/time changes |
| `os.clock()` | Time | High | CPU time varies |
| `os.getenv()` | Environment | High | Environment variables can change |
| `os.tmpname()` | System | High | Generates unique temporary filenames |

### Other Sources of Non-Determinism

**Important:** Beyond the wrapped Lua functions above, these operations are also non-deterministic and should be checkpointed:

**File I/O (File primitive):**
```lua
-- ❌ UNSAFE: File contents can change between executions
local data = File.read("config.json")
Worker()
-- data might be different if file changed

-- ✅ SAFE: Checkpoint the file read
state.data = Step.checkpoint(function()
    return File.read("config.json")
end)
Worker()
-- state.data is preserved from checkpoint
```

**Network I/O (Tool primitive with HTTP/API calls):**
```lua
-- ❌ UNSAFE: API responses vary
local response = http_client.get("https://api.example.com/data")
Worker()

-- ✅ SAFE: Checkpoint the API call
state.response = Step.checkpoint(function()
    return http_client.get("https://api.example.com/data")
end)
```

**File existence checks:**
```lua
-- ❌ UNSAFE: Files can be created/deleted
if File.exists("output.txt") then
    -- File might exist on first run but not replay
end

-- ✅ SAFE: Checkpoint the check
state.file_exists = Step.checkpoint(function()
    return File.exists("output.txt")
end)
if state.file_exists then
    -- Consistent on replay
end
```

**Best Practice:** Any operation that touches external state (files, network, databases, environment) should be wrapped in `Step.checkpoint()` or called from within an already-checkpointed operation (like inside an agent's tool).

### Runtime Warnings

Tactus automatically detects non-deterministic operations outside checkpoints:

```lua
main = procedure("main", {
    input = {},
    output = {value = {type = "number"}}
}, function()
    local x = math.random()  -- ⚠️ WARNING!
    return {value = x}
end)
```

Output:
```
======================================================================
DETERMINISM WARNING: math.random() called outside checkpoint
======================================================================

Non-deterministic operations must be wrapped in checkpoints for durability.

To fix, wrap your code in a checkpoint:

  -- Lua example:
  local random_value = Step.checkpoint(function()
    return math.random()
  end)

Or use checkpoint() directly:

  local result = checkpoint(function()
    -- Your non-deterministic code here
    return math.random()
  end)

Why: Tactus uses checkpointing for durable execution. Operations outside
checkpoints may produce different results on replay, breaking determinism.

======================================================================
```

### Strict Mode (Recommended for Production)

Enable strict mode to turn warnings into errors:

**Via `.tac.yml` config:**
```yaml
strict_determinism: true
```

**Via Python API:**
```python
runtime = TactusRuntime(
    storage=storage,
    external_config={"strict_determinism": True}
)
```

With strict mode enabled, non-deterministic operations outside checkpoints will **halt execution** instead of just warning.

### Multi-Layer Protection

Tactus provides multiple layers of determinism protection:

**1. Runtime Warnings (Implemented)**

Safe library wrappers intercept non-deterministic functions and warn when called outside checkpoints. This catches errors at execution time.

**2. Strict Mode (Implemented)**

Throws errors instead of warnings. Use this in production to enforce determinism.

**3. Parser Linting (Future)**

Static analysis will detect at parse time:
- Non-deterministic functions outside checkpoints
- State mutations outside checkpoints
- Variables used across checkpoint boundaries

```
Warning: os.time() called outside checkpoint at line 5
  Suggestion: Store result in state before checkpoint

Warning: Local variable 'timestamp' used after checkpoint at line 7
  Suggestion: Use state.timestamp instead
```

**4. Determinism Testing (Recommended)**

Write tests that verify deterministic execution:

```python
import pytest
from tactus.core.runtime import TactusRuntime
from tactus.adapters.memory import MemoryStorage

@pytest.mark.asyncio
async def test_procedure_determinism():
    """Test that procedure produces identical execution logs."""
    source = "..." # Your procedure code
    storage = MemoryStorage()

    # Run twice with same input
    runtime1 = TactusRuntime(procedure_id="run1", storage_backend=storage)
    result1 = await runtime1.execute(source=source, context={}, format="lua")

    runtime2 = TactusRuntime(procedure_id="run2", storage_backend=storage)
    result2 = await runtime2.execute(source=source, context={}, format="lua")

    # Verify execution logs match
    assert result1["success"] and result2["success"]
    assert result1["result"] == result2["result"]
```

### Common Mistakes

**❌ Mistake 1: Random numbers in local variables**
```lua
local request_id = math.random(100000)  -- ⚠️ Lost on replay
Worker()
Log.info("Request ID: " .. request_id)  -- ❌ undefined on replay
```

**✅ Fix: Use state**
```lua
state.request_id = Step.checkpoint(function()
    return math.random(100000)
end)
Worker()
Log.info("Request ID: " .. state.request_id)  -- ✅ Available on replay
```

**❌ Mistake 2: Timestamps outside checkpoints**
```lua
local start_time = os.time()  -- ⚠️ Different on each replay
Worker()
local elapsed = os.time() - start_time  -- ❌ Wrong calculation
```

**✅ Fix: Checkpoint before use**
```lua
state.start_time = Step.checkpoint(function()
    return os.time()
end)
Worker()
state.end_time = Step.checkpoint(function()
    return os.time()
end)
local elapsed = state.end_time - state.start_time  -- ✅ Correct
```

**❌ Mistake 3: Conditional logic based on non-checkpointed random values**
```lua
if math.random() > 0.5 then  -- ⚠️ Different condition on replay
    Worker()
else
    Publisher()
end
```

**✅ Fix: Checkpoint the decision**
```lua
state.should_use_worker = Step.checkpoint(function()
    return math.random() > 0.5
end)

if state.should_use_worker then
    Worker()
else
    Publisher()
end
```

### Why Checkpoint-and-Replay?

Tactus uses checkpoint-and-replay (like AWS Lambda Durable Functions) rather than state snapshots (like LangGraph) because:

1. **Simplicity**: Only need to persist operation results, not full memory state
2. **Debuggability**: Execution log shows exactly what happened
3. **Portability**: Same checkpoints work across different runtime environments
4. **Efficiency**: No need to serialize/deserialize large state objects

The trade-off is requiring deterministic code between checkpoints, which these safety features help enforce.

## Runtime Architecture

### Execution Context

```python
@dataclass
class ExecutionContext:
    procedure_id: str
    execution_log: list[CheckpointEntry]
    replay_index: int
    state: dict
    deps: dict
    storage: StorageBackend
    
    def checkpoint(self, name: str, operation_type: str, fn: Callable) -> Any:
        """Universal checkpoint mechanism."""
        
        # Replay mode: return cached result
        if self.replay_index < len(self.execution_log):
            cached = self.execution_log[self.replay_index]
            self.replay_index += 1
            return cached["result"]
        
        # Execute mode: run and checkpoint
        result = fn()
        
        self.execution_log.append({
            "position": self.replay_index,
            "name": name,
            "type": operation_type,
            "result": result,
            "timestamp": datetime.utcnow().isoformat()
        })
        self.replay_index += 1
        
        self._save_checkpoint()
        return result
    
    def _save_checkpoint(self):
        self.storage.save_checkpoint(self.procedure_id, {
            "execution_log": self.execution_log,
            "state": self.state,
            "replay_index": self.replay_index,
            "status": self._current_status()
        })
```

### Agent Primitive (Auto-Checkpoint)

```python
class AgentPrimitive:
    def __init__(self, agent_name: str, config: dict, context: ExecutionContext):
        self.agent_name = agent_name
        self.config = config
        self.context = context
        self.pydantic_agent = self._create_pydantic_agent(config)
        self.messages: list = []
        self.output: Any = None
    
    def turn(self, options: dict | None = None) -> None:
        checkpoint_name = f"{self.agent_name}_turn_{self.context.next_id()}"
        
        result = self.context.checkpoint(
            name=checkpoint_name,
            operation_type="agent_turn",
            fn=lambda: self._execute_turn(options)
        )
        
        self.output = result["output"]
        self.messages = result["messages"]
    
    def _execute_turn(self, options: dict | None) -> dict:
        # Actual agent execution via Pydantic AI
        message = options.get("message") if options else ""
        result = self.pydantic_agent.run_sync(
            message,
            message_history=self.messages
        )
        return {
            "output": result.output,
            "messages": self.messages + result.new_messages()
        }
```

### Model Primitive (Auto-Checkpoint)

```python
class ModelPrimitive:
    def __init__(self, model_name: str, config: dict, context: ExecutionContext):
        self.model_name = model_name
        self.config = config
        self.context = context
        self.inference_backend = self._create_backend(config)
    
    def predict(self, input_data: Any) -> Any:
        checkpoint_name = f"{self.model_name}_predict_{self.context.next_id()}"
        
        return self.context.checkpoint(
            name=checkpoint_name,
            operation_type="model_predict",
            fn=lambda: self._execute_predict(input_data)
        )
    
    def _execute_predict(self, input_data: Any) -> Any:
        model_type = self.config.get("type")
        
        if model_type == "bert":
            return self._predict_transformers(input_data)
        elif model_type == "sklearn":
            return self._predict_sklearn(input_data)
        elif model_type == "http":
            return self._predict_http(input_data)
        elif model_type == "sagemaker":
            return self._predict_sagemaker(input_data)
        else:
            raise ValueError(f"Unknown model type: {model_type}")
    
    def _predict_http(self, input_data: Any) -> Any:
        response = requests.post(
            self.config["endpoint"],
            json=input_data,
            timeout=self.config.get("timeout", 30)
        )
        response.raise_for_status()
        return response.json()
```

### Procedure Callable (Auto-Checkpoint)

When a procedure is defined, it returns a callable that auto-checkpoints:

```python
class ProcedureCallable:
    def __init__(self, name: str, config: dict, run_fn: Callable, context: ExecutionContext):
        self.name = name
        self.input_schema = config.get("input", {})
        self.output_schema = config.get("output", {})
        self.state_schema = config.get("state", {})
        self.run_fn = run_fn
        self.context = context
    
    def __call__(self, input_data: dict) -> dict:
        checkpoint_name = f"{self.name}_{self.context.next_id()}"
        
        return self.context.checkpoint(
            name=checkpoint_name,
            operation_type="procedure_call",
            fn=lambda: self._execute(input_data)
        )
    
    def _execute(self, input_data: dict) -> dict:
        # Validate input against schema
        validated_input = self._validate_input(input_data)
        
        # Create nested execution context for sub-procedure
        nested_context = ExecutionContext(
            procedure_id=f"{self.context.procedure_id}/{self.name}",
            execution_log=[],
            replay_index=0,
            state=self._initialize_state(),
            deps=self.context.deps,
            storage=self.context.storage
        )
        
        # Inject input and run
        nested_context.input = validated_input
        result = self.run_fn(nested_context)
        
        # Validate output against schema
        return self._validate_output(result)
```

### Human Primitive (Auto-Checkpoint + Suspend)

```python
class HumanPrimitive:
    def __init__(self, context: ExecutionContext):
        self.context = context
    
    def approve(self, request: dict) -> bool:
        checkpoint_name = f"hitl_approve_{self.context.next_id()}"
        
        # Check if we have a cached response
        if self.context.replay_index < len(self.context.execution_log):
            cached = self.context.execution_log[self.context.replay_index]
            if cached.get("status") == "completed":
                self.context.replay_index += 1
                return cached["result"]
        
        # No cached response - create waiting checkpoint and suspend
        self.context.execution_log.append({
            "position": self.context.replay_index,
            "name": checkpoint_name,
            "type": "hitl_approval",
            "status": "waiting",
            "request": request,
            "timestamp": datetime.utcnow().isoformat()
        })
        self.context._save_checkpoint()
        
        raise SuspendExecution(
            checkpoint_name=checkpoint_name,
            request=request
        )
```

### Explicit Checkpoint Primitive

```python
def checkpoint_primitive(context: ExecutionContext) -> None:
    """
    Explicitly save current state without creating an operation entry.
    Used after expensive computations or before risky operations.
    """
    checkpoint_name = f"explicit_{context.next_id()}"
    
    # During replay, just advance past this checkpoint
    if context.replay_index < len(context.execution_log):
        cached = context.execution_log[context.replay_index]
        if cached.get("type") == "explicit_checkpoint":
            context.replay_index += 1
            return
    
    # Record the explicit checkpoint
    context.execution_log.append({
        "position": context.replay_index,
        "name": checkpoint_name,
        "type": "explicit_checkpoint",
        "state_snapshot": copy.deepcopy(context.state),
        "timestamp": datetime.utcnow().isoformat()
    })
    context.replay_index += 1
    context._save_checkpoint()
```

This is exposed to Lua as simply `checkpoint()`.

## Invocation API

### Starting Fresh

```python
result = await runtime.execute(
    procedure="customer_support.tactus.lua",
    input={"user_message": "I need help with my bill"},
    procedure_id="run_abc123"  # Optional, auto-generated if omitted
)

# Typed output from procedure
print(result.output)  # {"response": "...", "resolved": true}
print(result.status)  # "completed"
```

### Resuming from Checkpoint

```python
# After human responds to HITL request
result = await runtime.resume(
    procedure_id="run_abc123",
    hitl_response={"approved": True}  # Injected into waiting checkpoint
)
```

### Checking Status

```python
status = await runtime.get_status("run_abc123")
# Returns: "running" | "waiting_for_human" | "completed" | "failed"

checkpoint = await runtime.get_checkpoint("run_abc123")
# Returns full checkpoint data for inspection
```

### Input Validation

```python
# If procedure defines: input = {user_message = {type = "string", required = true}}

# This succeeds
result = await runtime.execute(
    procedure="customer_support.tactus.lua",
    input={"user_message": "Help!"}
)

# This fails with validation error
result = await runtime.execute(
    procedure="customer_support.tactus.lua",
    input={}  # Missing required field
)
# Raises: InputValidationError("Missing required field: user_message")
```

## Comparison with Alternatives

### vs. Pydantic Graph

| Aspect | Pydantic Graph | Tactus |
|--------|---------------|--------|
| Language | Python classes | Lua DSL |
| Control flow | Return next node | Normal if/else |
| Checkpoint granularity | Per-node | Per-operation (auto) |
| Node definition | Required (dataclasses) | Optional (steps) |
| Type safety | Full Python typing | Runtime validation |
| Learning curve | Graph paradigm | Natural imperative |

### vs. LangGraph

| Aspect | LangGraph | Tactus |
|--------|-----------|--------|
| Persistence | State + position snapshot | Execution log replay |
| Resume mechanism | Jump to checkpoint | Replay from start |
| Graph definition | Required | Not required |
| Checkpoint control | Explicit | Automatic |

### vs. AWS Lambda Durable Functions

| Aspect | Lambda Durable | Tactus |
|--------|---------------|--------|
| Execution model | Same (replay) | Same (replay) |
| Language | JavaScript/Python | Lua |
| Environment | AWS only | Portable |
| Step definition | `context.step()` | Auto or explicit |

## Implementation Phases

### Phase 1: Core Runtime
- Execution context with checkpoint/replay
- State management and persistence
- Basic storage backends (Memory, File)

### Phase 2: Agent Integration
- Agent primitive with auto-checkpointing
- Pydantic AI integration
- Conversation history management
- Tool call checkpointing

### Phase 3: Model Integration
- Model primitive with auto-checkpointing
- HTTP endpoint backend
- HuggingFace transformers backend
- Scikit-learn backend

### Phase 4: HITL
- Human primitives (approve, input)
- Suspend/resume mechanism
- Callback URL generation

### Phase 5: Production Storage
- PostgresStorage implementation
- DynamoDBStorage implementation
- Connection pooling and reliability

### Phase 6: Developer Experience
- Parser-based linting for determinism
- Mermaid diagram generation
- Debugging tools and visualization

### Phase 7: Advanced Features
- Parallel step execution
- Retry policies per step
- Timeout handling
- Workflow composition

## Open Questions

1. **Timeout handling**: How should long-running HITL requests be handled? Default response? Escalation?

2. **Versioning**: What happens when procedure code changes between checkpoint and resume?

3. **Large state**: Should we support external state references for large data (S3 pointers, etc.)?

4. **Observability**: Integration with Logfire/OpenTelemetry for tracing?

5. **Error recovery**: Retry policies, dead letter queues, manual intervention?
