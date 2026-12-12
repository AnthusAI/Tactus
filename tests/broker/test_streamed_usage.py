import asyncio
from types import SimpleNamespace

from tactus.broker.server import _one_chunk_stream, _usage_from_completion


def test_a_finished_completion_streamed_as_one_chunk_keeps_its_token_usage() -> None:
    completion = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="hi", tool_calls=None))],
        usage=SimpleNamespace(prompt_tokens=12, completion_tokens=5, total_tokens=17),
    )

    async def collect_chunks():
        return [chunk async for chunk in _one_chunk_stream(completion)]

    chunks = asyncio.run(collect_chunks())

    assert _usage_from_completion(chunks[0]) == {
        "prompt_tokens": 12,
        "completion_tokens": 5,
        "total_tokens": 17,
    }
