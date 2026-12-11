# Decisions

A decision model answers closed questions about evidence. You give it some evidence (a message, a record, a conversation) and a set of questions, and it returns one calibrated answer per question: a probability for a yes or no question, one of your options for a choice, a level on your scale for a score. It does not write text.

In Tactus, a `Decision` block declares the questions once. Calling it sends the evidence and every question in one request and returns one answer per question.

```lua
triage = Decision {
    provider = "typesafe",
    model = "jev-1.14.0",

    questions = {
        wants_refund = question.yes_no {
            "The customer is asking for a refund.",
            yes_above = 0.7,
            no_below = 0.3,
        },

        queue = question.choice {
            "Which queue should handle this message?",
            options = {
                billing = "Charges, refunds and invoices",
                technical = "The product is not working",
                sales = "Buying, upgrading or pricing",
            }
        },

        urgency = question.score {
            "How urgent is this message?",
            levels = { "low", "medium", { high = "Threatens to leave or names a deadline" } },
        },
    }
}

Procedure {
    input = { message = field.string{required = true} },
    output = { queue = field.string{required = true}, urgent = field.boolean{required = true} },
    function(input)
        local answers = triage(input.message)

        if answers.wants_refund.verdict == "unsure" then
            Human.review({ message = "Is this a refund request?", artifact = input.message })
        end

        return {
            queue = answers.queue.choice,
            urgent = answers.urgency.level == "high",
        }
    end
}
```

The same block runs on OpenAI's Decisions API by changing two lines: `provider = "openai"` and `model = "gpt-6-luna"`. Nothing else in the procedure changes.

Runnable versions of everything on this page are in `examples/74-decision-triage.tac` through `examples/77-decision-across-a-pause.tac`. Each runs without a key: `tactus test examples/74-decision-triage.tac --mock`.

## When to use a decision, an agent, or Classify

| You need | Use |
| --- | --- |
| A yes or no, a category or a rating, with a number you can put a threshold on | `Decision` |
| Many checks on the same evidence in one request | `Decision` |
| A check whose answer gates an action in policy | `Decision` |
| Written text, a plan, tool calls, or a multi-step conversation | `Agent` |
| A category from a general model when you have no decision model key | `Classify` |

A decision model's numbers are calibrated: among the answers it gives with probability 0.9, about nine in ten are right. An agent asked "how sure are you?" gives no such guarantee. That is the reason to put a decision in front of anything that matters, and the reason thresholds are worth declaring.

A decision is not the right tool when the answer needs explaining, when the options are not known in advance, or when the evidence is too large for one request.

## The Decision block

```lua
name = Decision {
    provider = "typesafe",          -- or "openai"
    model = "jev-1.14.0",
    questions = { ... },            -- required: one or more named questions
    provider_options = { ... },     -- optional: see Providers
    timeout_seconds = 30,           -- optional: 30 by default
}
```

The name on the left is the decision's name. Mocks, specifications and policy rules all refer to it by that name. `Decision "name" { ... }` declares the same thing with the name as a string; fetch it where it is used with `local name = Decision("name")`.

`provider` and `model` can be left out of the block when the configuration sets defaults (see [Configuration](#configuration)). Pin a dated model version in the block for anything in production, because thresholds are tuned against one model's calibration.

`tactus validate` checks the block and its questions before anything runs: a misspelled field, an unknown provider or question builder, a threshold outside 0 to 1, levels that are not an ordered list. It does not check mocks, specification steps or policy rules. `tactus test --mock` checks the mocks and steps, and `tactus policy validate` checks the rules against the decision's recorded fields.

## Questions

Every question is built with `question.<type> { "instruction", ... }`. The first value is the instruction: a statement or question the model judges against the evidence. Instructions can use `{input.name}` and `{state.name}`, filled in when the decision is called.

### question.yes_no

```lua
is_complaint = question.yes_no {
    "The customer is complaining.",
    yes = "They express dissatisfaction with the product or service",   -- optional
    no = "They only ask a neutral question",                            -- optional
    yes_above = 0.8,                                                    -- optional
    no_below = 0.2,                                                     -- optional
}
```

The answer is the probability that the statement is true. `yes` and `no` describe what each answer means when the instruction alone leaves room for doubt.

### question.choice

```lua
queue = question.choice {
    "Which queue should handle this message?",
    options = {
        billing = "Charges, refunds and invoices",
        technical = "The product is not working",
        sales = true,                      -- a name with no description
    },
    unsure_below = 0.6,                    -- optional
}
```

`options` is a table of names to descriptions, or a plain list of names such as `options = { "billing", "technical", "sales" }`. A choice needs at least 2 options and takes at most 255. The model picks exactly one.

### question.score

```lua
urgency = question.score {
    "How urgent is this message?",
    levels = { "low", "medium", { high = "Threatens to leave or names a deadline" } },
    unsure_below = 0.5,                    -- optional
}
```

`levels` is an ordered list from lowest to highest, with 2 to 10 entries. Each entry is a name, or one name with its description. The list must be ordered because a score is a position on the scale: the first level is 0.

### question.box

`question.box` locates something in an image. Images in evidence are not available in this release, so a `question.box` fails when the procedure loads, with a message that says so.

## Answers

A call returns a table with one entry per question, under the question's name.

| Question | Fields |
| --- | --- |
| `yes_no` | `probability` (0 to 1) |
| `choice` | `choice` (an option name), `confidence` (0 to 1), `probabilities` (option name to probability) |
| `score` | `score` (a number from 0 to the last level's position), `level` (the name of the nearest level), `confidence`, `probabilities` (level name to probability) |

Every answer also has `type`, `refused` (see below), and `verdict` when the question declares a threshold.

```lua
local answers = triage(input.message)

answers.wants_refund.probability      -- 0.98
answers.wants_refund.verdict          -- "yes"
answers.queue.choice                  -- "billing"
answers.queue.probabilities.billing   -- 1.0
answers.urgency.score                 -- 2.0
answers.urgency.level                 -- "high"
```

`confidence` is the provider's own measure of how settled the answer is. It is not always equal to the highest probability, so use `confidence` (through `unsure_below`) for "is this answer firm" and `probabilities` for "how likely is each outcome".

A score is fractional on purpose. `1.4` on a three-level scale means the model put most of its weight on the middle level and some on the top one; `level` is the nearest level's name.

### Refusals

A provider can decline to answer one question (OpenAI does this for content its safety system blocks) while answering the rest. That answer is `{ refused = true }` with no numbers, and its `verdict` is `"unsure"` when the question declares a threshold. Check `refused` before reading numbers from a question that might be refused.

## Thresholds and verdicts

A threshold turns a number into a three-way verdict, so the uncertain middle is explicit instead of silently rounding to yes or no.

| Question | Threshold | `verdict` |
| --- | --- | --- |
| `yes_no` | `yes_above`, `no_below` | `"yes"` at or above `yes_above`, `"no"` at or below `no_below`, otherwise `"unsure"` |
| `choice` | `unsure_below` | the chosen option, or `"unsure"` when `confidence` is below the threshold |
| `score` | `unsure_below` | the level name, or `"unsure"` when `confidence` is below the threshold |

With only `yes_above`, the verdict is `"yes"` or `"unsure"`. With only `no_below`, it is `"no"` or `"unsure"`. A question with no threshold has no `verdict` field; compare its numbers yourself.

Treat `"unsure"` as its own branch. The usual thing to do with it is ask a person:

```lua
if answers.safe_to_send.verdict == "yes" then
    send_reply({ body = draft })
elseif answers.safe_to_send.verdict == "unsure" then
    if Human.approve({ message = "Send this reply?", artifact = draft }) then
        send_reply({ body = draft })
    end
end
```

Choose thresholds from data, not by feel: run the decision over labelled examples and pick the point where the error rate is acceptable. Thresholds belong to one model version, so re-check them when you change `model`.

## Evidence

The first value of a call is the evidence. It can be:

```lua
triage("I was charged twice.")                                   -- a string

triage({ message = input.message, account = { plan = "pro" } })  -- a table of named parts

triage({                                                         -- a conversation
    { role = "user", content = "I have a question about my bill." },
    { role = "assistant", content = "Of course. What would you like to know?" },
    { role = "user", content = "Why was I charged twice?" },
})
```

A table of named parts is sent as structured data, so the model sees which part is which. A conversation is sent as a message history.

Evidence goes to the provider and nowhere else. It is not written to the checkpoint, the policy history or the run log. Only answers and usage are kept.

## Questions added at call time

Some checks are only known when the procedure runs. Add them in the second value of the call:

```lua
local answers = compliance(input.reply, {
    questions = {
        promises_refund = question.yes_no { "The reply promises a refund.", yes_above = 0.5 },
    }
})
```

The call answers the block's questions and the added ones together. An added question cannot reuse a declared name. A mock must answer added questions too, and a scenario can answer one with the same `Given the decision ... answers ...` step. Added questions are not known to policy (see [Policy](#policy)), so a rule cannot refer to them; declare a question in the block when a rule depends on it.

When a call has more questions than the provider takes in one request (OpenAI takes 400), Tactus splits it into several requests and merges the answers. `last_call().request_count` says how many were sent.

## Facts about the last call

```lua
local last_call = triage.last_call()

last_call.provider                    -- "typesafe"
last_call.model                       -- "jev-1.14.0": the version that answered
last_call.question_count              -- 3
last_call.request_count               -- 1
last_call.duration_ms                 -- 412.7
last_call.usage.input_tokens          -- 405
last_call.usage.output_tokens         -- 72
last_call.usage.cached_input_tokens   -- 0
```

`model` is the version that actually answered, which matters when the block names a moving alias such as `jev-latest`. `last_call()` returns nil before the first call.

## Providers

| | Typesafe (Jev) | OpenAI Decisions |
| --- | --- | --- |
| `provider` | `"typesafe"` | `"openai"` |
| Models | `jev-latest`, dated versions such as `jev-1.14.0` | `gpt-6-luna` |
| Key | `TYPESAFE_API_KEY` | `OPENAI_API_KEY` |
| `yes_no`, `choice`, `score` | yes | yes |
| Questions per request | no fixed limit | 400 (Tactus splits larger calls) |
| Refuses single questions | no | yes |
| `provider_options` | `long_context = true` | `prompt_cache_key`, `prompt_cache_options` |

Both columns were checked against the real services with the same procedure, and both return the same answer fields.

`provider_options` passes a provider's own settings through without making the block vendor-specific. An option the chosen provider does not use is ignored with a warning, so a block can carry options for both. `long_context = true` allows evidence past Jev's normal length, at the provider's higher price.

The Tactus names differ from the providers' own on purpose, so a procedure reads the same on either: Jev calls a yes or no question a "noul" and OpenAI calls it a "predicate"; Tactus calls it `yes_no`.

## Configuration

Keys are read from the environment, from a `.env` file next to the procedure, or from `.tactus/config.yml`:

```yaml
typesafe:
  api_key: "..."
openai:
  api_key: "..."

default_decision_provider: typesafe
default_decision_model: jev-1.14.0
```

With the two defaults set, a block can leave out `provider` and `model`. The environment variables are `TYPESAFE_API_KEY`, `OPENAI_API_KEY`, `DEFAULT_DECISION_PROVIDER` and `DEFAULT_DECISION_MODEL`.

A call with no key fails with a message that names the variable to set.

## Testing with mocks

`tactus test --mock` never contacts a provider. Give each decision its answers in `Mocks`, by question name:

```lua
Mocks {
    triage = {
        returns = { wants_refund = 0.93, queue = "billing", urgency = "high" }
    }
}
```

A mocked value is the short form of an answer: a probability (or `true`/`false`) for `yes_no`, an option name for `choice`, a level name or a number for `score`. Tactus fills in the rest and applies the declared thresholds, so `verdict` is computed the same way as for a real answer. Use a table when a test needs a specific field, such as `urgency = { score = 1.4, confidence = 0.2 }` or `queue = { refused = true }`.

A mock must answer every question the call asks, and only those. The answers go inside `returns`. A decision with no mock fails in mock mode with a message showing what to add.

Answers can depend on the evidence. `contains:` searches the evidence as one text, so it also finds a word inside a named part or a message of a conversation. `returns` is the fallback when no condition matches:

```lua
Mocks {
    reply_check = {
        conditional = {
            { when = { evidence = "contains: guarantee" }, returns = { safe_to_send = 0.05 } },
        },
        returns = { safe_to_send = 0.97 },
    }
}
```

A scenario can set answers for itself, and check what was asked and answered:

```gherkin
Scenario: An unsure check is not a pass
  Given the procedure has started
  And the decision "reply_check" answers "safe_to_send" with 0.6
  And the input draft_reply is "Thanks."
  When the procedure runs
  Then the decision "reply_check" should be asked exactly 1 time
  And the answer "safe_to_send" of decision "reply_check" should be "unsure"
  And the output sent should be false
```

| Step | Meaning |
| --- | --- |
| `Given the decision "D" answers "Q" with V` | This scenario's answer for one question, over the mock's. Other questions still come from `Mocks`. V is a number, an option name or a level name |
| `Then the decision "D" should be asked exactly N times` | How many calls were made |
| `Then the decision "D" should not be asked` | No call was made |
| `Then the answer "Q" of decision "D" should be V` | With a string: the verdict, choice or level. With a number: the probability or score |

Steps you will usually want next to these:

| Step | Meaning |
| --- | --- |
| `Given the input <name> is "<value>"` | One input of the procedure |
| `Then the output <name> should be <value>` | One output; also `should not be` and `should exist` |
| `Given the human approves approval requests` / `Given the human rejects approval requests` | What `Human.approve` answers. Without either, a mocked person approves |
| `Then the <action> action should be denied by policy rule "<id>"` | A decision, or a tool called from procedure code, was refused by that rule; also `should be permitted by policy rule` |

`tactus test file.tac --mock --debug` prints every step pattern the runner knows.

`tactus run` also uses a decision's mock when the file declares one, like any other mock; the tell is `last_call().model == "mock"`, with zero tokens and a `request_count` of 0. To ask the real provider from a file that declares a mock, run `tactus run procedure.tac --real triage` (one decision) or `--real-all`. Inputs are passed with `--param message="..."`, and `--no-sandbox` runs without Docker.

Mocks test your procedure's logic around the answers. They do not test the questions. To see how a real model answers your questions, run the procedure with a key.

## Policy

Every `Decision` is a policy action named after it, in the groups `Tactus::Action::"Decision"` and `Tactus::Action::"Model"`. Two things follow.

**Policy can allow or forbid asking.** A rule on the group covers every decision; a rule on the name covers one.

```
@id("no_decisions_after_escalation")
forbid (principal, action in Tactus::Action::"Decision", resource)
when temporal { formerly within 1h Tactus::Action::"escalate"::response{} };
```

A rule that names one decision can read `context.input.provider`, `context.input.model` and `context.input.question_count`. A rule on a group cannot read the input, because the group's members have different inputs. A rule on the `"Model"` group, such as an operator's limit on model providers, applies to decisions as well as agents.

**Policy records the answers, and rules can require them.** This is the main use: an action that is only allowed after a decision passed.

```lua
Policy([[
@id("baseline")
permit (principal, action, resource);

@id("send_only_after_a_passed_check")
forbid (principal, action == Tactus::Action::"send_reply", resource)
unless temporal {
    formerly within 5m Tactus::Action::"reply_check"::response{ output.safe_to_send.verdict: "yes" }
};
]])
```

With this rule, `send_reply` cannot run unless `reply_check` answered `safe_to_send` with the verdict `"yes"` in the last five minutes. It does not matter what the procedure's code does or what an agent decides: the runtime refuses the call. An unsure answer is not a pass.

A refused call raises an error in procedure code, so wrap a call that policy may refuse in `pcall` when the procedure should carry on. Here is the whole file, with its tests:

```lua
reply_check = Decision {
    provider = "typesafe",
    model = "jev-1.14.0",
    questions = {
        safe_to_send = question.yes_no {
            "The reply is polite, accurate and makes no promise about refunds.",
            yes_above = 0.85,
            no_below = 0.30,
        },
    }
}

send_reply = Tool {
    description = "Send the reply to the customer",
    input = { body = field.string{required = true} },
    function(arguments)
        return "sent"
    end
}

Policy([[
@id("baseline")
permit (principal, action, resource);

@id("send_only_after_a_passed_check")
forbid (principal, action == Tactus::Action::"send_reply", resource)
unless temporal {
    formerly within 5m Tactus::Action::"reply_check"::response{ output.safe_to_send.verdict: "yes" }
};
]])

Mocks {
    reply_check = {
        conditional = {
            { when = { evidence = "contains: guarantee" }, returns = { safe_to_send = 0.05 } },
        },
        returns = { safe_to_send = 0.97 },
    }
}

Procedure {
    input = { draft_reply = field.string{required = true} },
    output = { sent = field.boolean{required = true}, verdict = field.string{required = true} },
    function(input)
        local answers = reply_check(input.draft_reply)
        local sent_without_error = pcall(function() return send_reply({ body = input.draft_reply }) end)
        return { sent = sent_without_error, verdict = answers.safe_to_send.verdict }
    end
}

Specification([[
Feature: A decision guards sending
  Scenario: A safe reply is sent
    Given the procedure has started
    And the input draft_reply is "Thanks for writing. We are looking into it."
    When the procedure runs
    Then the procedure should complete successfully
    And the output sent should be true

  Scenario: An unsafe reply is not sent
    Given the procedure has started
    And the input draft_reply is "We guarantee a refund today."
    When the procedure runs
    Then the output sent should be false
    And the output verdict should be "no"
    And the send_reply action should be denied by policy rule "send_only_after_a_passed_check"

  Scenario: An unsure check is not a pass
    Given the procedure has started
    And the decision "reply_check" answers "safe_to_send" with 0.6
    And the input draft_reply is "Thanks."
    When the procedure runs
    Then the answer "safe_to_send" of decision "reply_check" should be "unsure"
    And the output sent should be false
]])
```

This is `examples/75-decision-guards-an-action.tac`. A rule like this one also refuses the send after a person approves an unsure reply, because the rule asks for a passed check and nothing else. To let a person's approval open a second way, give that way its own tool and its own rule on `Tactus::Action::"human.approve"::response{ output.approved: true }`.

What is recorded for each declared question:

| Question | Recorded under `output.<question>` |
| --- | --- |
| `yes_no` | `probability`, `verdict` |
| `choice` | `choice`, `confidence`, `verdict` |
| `score` | `score`, `level`, `confidence`, `verdict` |

Write rules against `verdict`, `choice` and `level`. A pattern matches a recorded value by equality with a string, so a number such as a probability cannot be matched in a pattern; that is what thresholds and verdicts are for. `verdict` is recorded only for a question that declares a threshold, and a rule on the verdict of a question without one is rejected when the policy is checked. Numbers are recorded to four decimal places. Every temporal condition needs a `within` window, of at most 24 hours. Evidence is never recorded. Questions added at call time are not recorded.

`tactus policy schema procedure.tac` prints each decision's action with its fields. Specifications can check the outcome with the policy steps, such as `Then the send_reply action should be denied by policy rule "send_only_after_a_passed_check"`. The full policy guide is [POLICY.md](POLICY.md).

## Durability

Each call is one checkpoint. The checkpoint holds the answers and the facts about the call. When a run pauses (for a person, a timer or an event) and later resumes, the call returns the saved answers. The provider is not asked again, you are not charged again, and the answers cannot differ between the first run and its replay. `examples/77-decision-across-a-pause.tac` shows this.

This holds on every host, and has been run on each: locally, on a Lambda durable function and on AgentCore, a run asked OpenAI once, paused for a person, resumed, and returned the saved answers without a second request.

A deployed host needs the provider's key. For `provider = "openai"` it is the model key the host already has. For `provider = "typesafe"`, set `TACTUS_TYPESAFE_KEY_SECRET_ID` to the name of a Secrets Manager secret holding the key (see [DURABLE_LAMBDA.md](DURABLE_LAMBDA.md#model-key-from-secrets-manager)), or on AgentCore pass `--env TYPESAFE_API_KEY` (see [AGENTCORE.md](AGENTCORE.md)).

In short reactive runs, a decision is a cheap first step for an event handler, for example to decide whether an incoming message needs an agent at all.

## In the Docker sandbox

A sandboxed procedure holds no provider key. A decision asked inside the container is passed to the broker on the host, which adds the key and sends the request. The host only sends decision requests to the provider's own address, so a procedure cannot use this path to send the key anywhere else.

## Errors

| Situation | What happens |
| --- | --- |
| A mistake in the block or a question | `tactus validate` and `tactus run` report it before anything runs |
| A mistake in a mock (a missing question, an undeclared option, 90 for 0.9) | `tactus test --mock` fails with a message naming the question and what it accepts |
| A rule that names a field the decision does not record | `tactus policy validate` and the start of a run report it, listing the declared fields |
| No key for the provider | The call fails with a message naming the variable |
| The provider rejects the request | The call fails at once with the provider's status and message |
| The provider cannot be reached or times out | Tactus tries three times, then the call fails |
| Policy forbids the call | The call fails with the rule's id, like any other denied action |
| Empty evidence | The call fails before anything is sent |

A failed call raises an error in procedure code. Catch it with `pcall` when the procedure should carry on, for example by sending the item to a person.

## Not yet available

- Images in evidence and `question.box`.
- Jev through OpenRouter as a third provider.
- Using a decision model as the backend of `Classify`.
- Cost in `last_call()`. Token usage is reported; a price is not computed.
