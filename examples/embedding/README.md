# Embedding a reactive procedure in a Python service

`refund_desk_webhook_service.py` runs `examples/86-reactive-refund-desk.tac` inside a small local HTTP service, using only the public embedding surface.

| Step | Call |
| --- | --- |
| Start the procedure | `tactus.start("86-reactive-refund-desk.tac")` |
| Receive outbound messages | `running.on_outbound(callback)` |
| Pre-filter on the host | `matcher_from_dict(rule["matcher"]).matches(event)` over each rule's serialized matcher |
| Deliver an event | `running.send(event)` |
| Shut down | `running.stop()`, which waits for the handler in flight |

Pre-filtering is off by default, because an event no rule matches is still archived and feeds the morning digest, and heartbeat events reset the silence countdown. Start with `--drop-unmatched-events` to drop, on the host, events that no inspectable rule would match. A source with a plain-function `when` rule cannot be judged on the host, so its events are always forwarded.

## Run it

```bash
python examples/embedding/refund_desk_webhook_service.py --port 8086
```

It prints `{"listening": {"port": 8086}}`, then one `{"outbound": ...}` line per dispatched message.

```bash
curl -XPOST localhost:8086/events -d '{"source": "email", "id": "m-1041", "subject": "Refund please", "from": "ada@example.org"}'
curl localhost:8086/health
```

A delivered event answers `202` with `{"forwarded": true, "accepted": true}`; a duplicate id answers `accepted: false`; an undeclared source answers `422`. Press Ctrl-C (or send SIGTERM) to stop: the in-flight handler finishes, queued paced messages stay queued, and the process prints `{"stopped": true}` and exits 0.

## Test it

```bash
python -m pytest tests/reactive/test_refund_desk_embedding_example.py
```
