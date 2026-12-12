# Resuming a run

`tactus run` keeps its place on disk. Every run gets an id, saves the steps it has finished, and writes a trace you can look at afterward. If a run pauses, fails or is killed, you pick it up where it stopped instead of paying for the finished steps again. This page is the whole story: the commands, then the one rule that decides whether a rerun replays or starts over.

The example below runs on any machine with no model key. Save it as `adder.tac`:

```lua
Procedure {
    input = {
        n = field.number{required = true},
    },
    output = {
        total = field.number{required = true},
    },
    function(input)
        local total = Step.checkpoint(function()
            local running = 0
            for i = 1, input.n do
                running = running + i
            end
            return running
        end)
        return {total = total}
    end
}
```

## Every run has an id

```bash
$ tactus run adder.tac --param n=1 --no-sandbox
...
Result:
  {'total': 1}
Run id: adder-20261211-122640-eeea78
Trace: tactus trace-show adder-20261211-122640-eeea78

$ tactus run adder.tac --param n=5 --no-sandbox
...
Result:
  {'total': 15}
Run id: adder-20261211-122646-b20bf9
```

Each run is its own run. The second command does not return the first result: a finished run is never replayed.

The id is the file name, the start time and a short random suffix. Anywhere an id is wanted you can give its unique beginning, such as `adder-20261211-1226`.

## Where runs are saved

By default under `.tac/storage` in the folder you ran the command from (the same place `tactus policy` reads). Use `--storage-path DIR` to keep them somewhere else, and give the same directory to `tactus runs`, `tactus resume` and the trace commands. `--storage memory` keeps nothing: the run still gets an id, but it cannot be resumed and has no trace.

For each run the folder holds:

| File | What it is |
| --- | --- |
| `.tac/storage/traces/runs/<run id>.json` | The trace: status, inputs, result or error, and every step with the `.tac` line that made it. |
| `.tac/storage/cli-<file name>.json` | The saved steps of the latest run of that file, used to resume it. Its `status` says how that run ended (`COMPLETED`, `FAILED`, `WAITING_FOR_HUMAN`, `WAITING_FOR_TIME`, `WAITING_FOR_CHILDREN`). |

## List runs

```bash
$ tactus runs
                                      Runs
 Run id                          File       Status     Started           Inputs    Steps
 adder-20261211-122646-b20bf9    adder.tac  COMPLETED  2026-12-11 12:26  {"n": 5}      1
 adder-20261211-122640-eeea78    adder.tac  COMPLETED  2026-12-11 12:26  {"n": 1}      1
```

`--status PAUSED` narrows the list, `--limit` caps it, and `--all` includes runs that `--fresh` discarded.

## Look at a trace

```bash
$ tactus trace-list
$ tactus trace-show adder-20261211-122640-eeea78
$ tactus trace-show adder-20261211-122640-eeea78 --position 0     # one step, with its code context
$ tactus trace-export adder-20261211-122640-eeea78 trace.json
```

The `Source` column is the line in your `.tac` file that made the step, such as `adder.tac:9`. `--checkpoint` works as another name for `--position`.

## The replay rule

One rule decides what `tactus run FILE` does with the latest earlier run of that file:

| The earlier run | Same task, inputs and source | Inputs or source changed |
| --- | --- | --- |
| Finished (`COMPLETED`), or none | New run | New run |
| Paused (waiting for a person, a timer or child runs) | Resumes that run | Refused, with the id and what to do |
| Interrupted (killed or crashed; still `RUNNING`) | Resumes that run | Refused, with the id and what to do |
| Failed | Resumes that run and retries from the last finished step | New run; the failed run's saved steps are discarded and it is marked `DISCARDED` |

In words:

- A finished run is never replayed. A new run starts with empty state and no saved steps. If you want an old result, ask for it by id (below).
- Resuming replays the steps that already finished and carries on from the first one that did not. A model call that finished is not made again.
- "Same" means the same task name, the same parsed `--param` values, and the same text of the `.tac` file. Files the procedure imports, and operator policy files, are not part of it.
- A paused or interrupted run is never overwritten silently, because starting over would lose the place it was waiting at. The command stops with an error that names the run:

```
Error: Run adder-20261211-130001-4619bc of adder.tac has not finished (PAUSED),
and the inputs changed since it started.
Starting a new run would throw away the place that run is waiting at. Choose one:
  tactus resume adder-20261211-130001-4619bc   resume it with its original inputs (needs the original source)
  rerun this command with the original inputs and source to resume it
  rerun this command with --fresh to discard that run and start a new one
```

- Only one unfinished run of a file can keep its saved steps, because they are stored once per file. Starting a new run of the file replaces them, so `tactus resume` of an older run that a later run replaced says so.

## Resume a run by id

```bash
$ tactus resume adder-20261211-130001-4619bc
```

This runs the same file with the same task and inputs the run started with, and it replays the finished steps. The sandbox mode is remembered: a run started with `--no-sandbox` resumes without the sandbox, and `tactus resume <id> --sandbox` (or `--no-sandbox`) overrides it. The run's other options are not remembered: pass them again after the id and they go to `tactus run`, for example `tactus resume <id> --policy policy.yml`. What it does by the run's status:

- Paused, interrupted or failed: resumes it.
- Completed: prints the run's saved result and does nothing else. It never runs the procedure again.
- Discarded: refuses, because its steps are gone.
- Source file edited since: refuses, and tells you to restore the file or start over with `--fresh`.

## Pausing for a human answer

`Human.approve`, `Human.input` and the other Human requests need an answer from a person. Where that happens depends on whether the run has a terminal:

- On an interactive terminal (stdin and stdout are both terminals), `tactus run` prompts and waits in the process, as always.
- A run in the Docker sandbox cannot pause and resume. With no terminal it stops with an error that says so, instead of treating the question as refused. Use `--no-sandbox` for runs that must pause.
- With no terminal (CI, cron, a pipe, a subprocess) and no sandbox, it does not wait forever. It saves the run as `PAUSED` (the procedure is `WAITING_FOR_HUMAN`), prints one line naming the waiting request, the run id and the commands to answer it, and exits with code **75** (`EX_TEMPFAIL`). 75 means paused, not failed: a scheduler can treat it as "come back later".

```bash
$ tactus run ship.tac < /dev/null; echo $?
Paused: waiting for a human answer to approval request ... ('Ship it?'). Run id: ship-20261211-130001-4619bc. ...
75
$ tactus runs                       # the PAUSED run shows the request it waits on
$ tactus resume ship-20261211-130001-4619bc --answer yes
```

`--answer` records the answer (`yes`/`no` for an approval, text or JSON for an input) and resumes the run, which replays its finished steps and continues without asking again. Without `--answer`, `tactus resume <id>` on a terminal asks the question in place.

Choose explicitly with `--wait-for-human` (wait in the process even without a terminal; answer it with `tactus control` from another shell) or `--no-wait-for-human` (pause and exit even on a terminal). The same choice can be set with `wait_for_human: true|false` in the Tactus config. An explicit flag overrides the config, and the config overrides terminal detection.

## Start over on purpose

```bash
$ tactus run adder.tac --param n=5 --fresh
```

`--fresh` discards the saved steps of an unfinished earlier run of the file (it stays in `tactus runs --all` as `DISCARDED`) and starts a new run.

## Sessions and reactive runs

`tactus run --session NAME` and `tactus run --reactive` have their own rules. A session shares State and conversation history between runs and keeps its place under the session name, so it does not use run ids, and `tactus runs` does not list it. See [Reactive agents](REACTIVE_AGENTS.md).

## Under the Docker sandbox

In the sandbox the steps are saved inside the container, not on your machine. The run still gets an id and a trace with its inputs, result and status, but it has no steps to replay, so every rerun is a new run.

## Not covered here

[MANUAL_CHECKPOINT_TESTING.md](MANUAL_CHECKPOINT_TESTING.md) is the QA script for killing a run at different points and checking the saved steps. [DURABILITY.md](DURABILITY.md) is the design of the checkpoint-and-replay model.

## When Docker is not available

Without `--no-sandbox`, `tactus run` and `tactus resume` need a reachable Docker daemon. The check gives up after 5 seconds and exits with a `[SANDBOX ERROR]` message that names the reason (daemon not running, permission denied, no answer in time) instead of waiting. Start Docker, or pass `--no-sandbox` to run without isolation.
