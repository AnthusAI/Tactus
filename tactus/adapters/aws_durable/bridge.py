"""Runs the async TactusRuntime from the synchronous durable handler.

Durable handlers are plain synchronous functions and the SDK signals suspension with
BaseException subclasses. Those exceptions are captured inside the coroutine so the event
loop never handles them, and are re-raised unchanged once the loop has finished.
"""

import asyncio
import threading
from typing import Any, Awaitable, Callable, Dict


def run_coroutine_to_completion(coroutine_factory: Callable[[], Awaitable[Any]]) -> Any:
    outcome: Dict[str, Any] = {}

    async def capture_outcome() -> None:
        try:
            outcome["value"] = await coroutine_factory()
        except BaseException as raised:
            outcome["raised"] = raised

    try:
        asyncio.get_running_loop()
        loop_is_running_in_this_thread = True
    except RuntimeError:
        loop_is_running_in_this_thread = False

    if loop_is_running_in_this_thread:
        worker_thread = threading.Thread(target=lambda: asyncio.run(capture_outcome()))
        worker_thread.start()
        worker_thread.join()
    else:
        asyncio.run(capture_outcome())

    if "raised" in outcome:
        raise outcome["raised"]
    return outcome["value"]
