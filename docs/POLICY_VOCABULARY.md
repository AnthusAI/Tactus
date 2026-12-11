# Policy vocabulary (design note)

This note fixes the names that Tactus policies are written against. Users write rules against these names, so changing one breaks their policies. The code is `tactus/policy/vocabulary.py`; the user guide is [POLICY.md](POLICY.md).

## Namespace and action groups

Everything lives in the Dogwood namespace `Tactus`.

| Group | Members | Milestone |
| --- | --- | --- |
| `Tactus::Action::"Tool"` | one action per tool an agent can call, named after the tool | 1 |
| `Tactus::Action::"McpTool"` | tools served by MCP servers | 3 |
| `Tactus::Action::"Model"` | model calls | 3 |
| `Tactus::Action::"Decision"` | one action per `Decision` block, named after it; each is also in `"Model"`. Its `response` records the answers under `output.<question>` (see [DECISIONS.md](DECISIONS.md#policy)) | decisions |
| `Tactus::Action::"Procedure"` | sub-procedure calls | 3 |
| `Tactus::Action::"Human"` | human interactions | 3 |
| `Tactus::Action::"File"`, `"Web"`, `"Host"` | file, web and host access | later |
| `Tactus::Action::"Event"` | `event.receive`, an event entering a reactive procedure's handling | reactive |
| `Tactus::Action::"Timer"` | `timer.fire`, a timer or silence rule about to fire | reactive |
| `Tactus::Action::"Outbox"` | `outbox.send`, a message about to be dispatched | reactive |

The group names are reserved now so they do not change when the actions arrive.

## Principal, resource and context

- **Principal:** one per run, `Tactus::Principal::"<procedure name>"`. Agents are not principals. Dogwood keeps history per principal, so if each agent were a principal, one agent's rules could not see what another agent (or a human approval) did.
- **Resource:** the run, `Tactus::Run::"<run id>"`.
- **Context:** `input` (the tool's arguments), `tactus.agent`, `tactus.procedure`, `tactus.depth`, and `system.now` (a Cedar `datetime`).

## Events

Dogwood's default event schema is used unchanged. `request` is the only kind that is decided; `response` (the tool returned) and `error` (the tool failed) are history. A request is history too once decided, whether it was allowed or denied, so rules that count attempts see denied attempts.

No tool output is logged. Tactus tools do not declare output schemas, so the action schema declares none and a `response` carries only the input. Checked with dogwood-aws 1.2.0: a `response` with no output against an action with no declared output is accepted.

## Reactive actions

| Action | Group | `context.input` | Recorded as |
| --- | --- | --- | --- |
| `event.receive` | `Event` | `source`, `kind`, `id` (empty string when the event has none) | `request` then `response`, never decided |
| `timer.fire` | `Timer` | `name`, `kind` (`"timer"` or `"silence"`) | `request` decided before the handler; `response` recorded when allowed |
| `outbox.send` | `Outbox` | `channel`, `id`, `to`, `subject`, `body_length` | `request` decided at dispatch; `response` recorded after delivery |

The body of a message is never recorded, only its length. These actions are declared in every action schema, so a policy may name them in any procedure.

## Window pruning

`tactus/policy/temporal_window_analysis.py` reads the longest `within` window of each layer's policy text (`formerly`, `previous`, `since`, and the `count_within` macro; `count` and `sum` contain a `formerly within`). A temporal rule whose operators have no readable window makes that layer unbounded, and no pruning happens anywhere. Dogwood 1.2.0 rejects a `within` longer than 24 hours and requires a window on every operator, so unbounded rules are a guard for other Dogwood versions. Events older than the longest window plus 60 seconds are dropped from each layer's authorizer and from the stored history of the run. Fingerprint records and other runs' records are never compacted.

## Timestamps

Whole seconds, assigned by Tactus as the later of the wall clock and the last timestamp used, because Dogwood requires timestamps that never decrease on one authorizer.

## Input types

| JSON schema of the tool input | Dogwood type | Value when the agent omits it |
| --- | --- | --- |
| `string` | `String` | `""` |
| `integer` | `Long` | `0` |
| `number` | `decimal` with 4 places; a value with more places is refused, not rounded | `0.0000` |
| `boolean` | `Bool` | `false` |
| `array` with typed `items` | `Set` of that type | empty set |
| `object` with `properties` | record of those fields | record of empty values |
| anything else (no type, `{}` items, `object` without properties) | `String`: text as is, other values as JSON | `"null"` |

Nullable `anyOf: [T, null]` is read as `T`. Tactus's `field.array` declares items as `{}`, so its elements are strings.

**Optional fields are filled in.** Dogwood 1.2's default event schema requires every declared input field to be logged, and dogwood-aws 1.2.0 treats an empty `input` record as missing. A request that leaves out an optional field is therefore nonconforming and denied (checked: `done` called without `reason` was denied). Tactus fills omitted fields with the empty values above, for the policy only; the tool receives what the agent sent. A tool with no input fields has no `input` attribute at all.

**Strict inputs.** A call with an argument the tool does not declare is denied by Tactus before Dogwood is asked, with the reason `input field "<name>" is not declared by the tool`.

**Loose declarations.** A field the policy can only see as JSON text is logged as a warning when the run starts, naming the tool and field.

## Policy layers

Two layers exist: `operator` and `author`. Each present layer has its own Dogwood authorizer, built from its own policy text against the same action schema, and every request and outcome goes to every layer, so their histories match. An action is allowed only when every present layer allows it. The layers are never concatenated into one policy set: with a merged set, an author's blanket `permit` satisfies an operator allow-list that does not mention the action, so a refund of 5000 passed an operator cap of 100 (checked in dogwood-aws 1.2.0, and in `tests/policy/test_layered_policy_decision_point.py`).

A denial names each refusing layer in reporting order, operator first: `Denied by policy (operator: refund_cap; author: one_refund_per_order)`. `policy.decision` events carry the combined verdict and a `layer_decisions` list with each layer's verdict, deciding rules and reason.

The operator layer is fitted to each procedure. Its policy text is split into statements; a statement whose scope constrains `action` to names none of which is a procedure tool or a reserved group is blanked (spaces, line breaks kept, so diagnostics keep their line numbers) and reported as set aside. Every other action name in the operator text that is not a procedure tool is declared as an extra member of `Tactus::Action::"Tool"` with no input, so references to it type-check and its events never occur. The author layer is not fitted: an unknown tool there is an error.

## Rule identity

Dogwood reports deciding rules by position. Tactus maps positions to each rule's `@id` in source order, using Dogwood's own `explain` output, and names a rule without `@id` by its position counting from 1 (`rule 3`). When no rule decided a denial, the reason is `no rule permits Tactus::Action::"<tool>"`.

## Which tools are governed

The action schema is built after agents are set up, from the tools in each agent's toolsets, with the agent-name prefix removed. Tools reached only through an MCP `call_tool` toolset are not in the schema and are not governed until milestone 3.
