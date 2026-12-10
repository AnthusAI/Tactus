import asyncio
from types import SimpleNamespace

import litellm

from tactus.broker.server import OpenAIChatBackend


def fake_response():
    return SimpleNamespace(
        id="resp_1",
        model="gpt-6-luna",
        status="completed",
        output=[
            SimpleNamespace(
                type="message", content=[SimpleNamespace(type="output_text", text="hello")]
            ),
            SimpleNamespace(
                type="function_call",
                call_id="call_1",
                id="fc_1",
                name="lookup_order",
                arguments='{"order_id": "A100"}',
            ),
        ],
        usage=SimpleNamespace(input_tokens=5, output_tokens=7),
    )


def test_gpt6_models_go_to_the_responses_api_with_an_output_limit_not_max_tokens(monkeypatch):
    sent = {}

    async def fake_aresponses(**request):
        sent.update(request)
        return fake_response()

    async def refuse_chat_completions(**request):
        raise AssertionError("GPT-6 models must not use chat completions")

    monkeypatch.setattr(litellm, "aresponses", fake_aresponses)
    monkeypatch.setattr(litellm, "acompletion", refuse_chat_completions)
    tools = [{"type": "function", "function": {"name": "lookup_order", "parameters": {}}}]

    completion = asyncio.run(
        OpenAIChatBackend().chat(
            model="openai/gpt-6-luna",
            messages=[{"role": "user", "content": "Look up A100"}],
            max_tokens=1000,
            stream=False,
            tools=tools,
        )
    )

    assert "max_tokens" not in sent and sent["max_output_tokens"] == 1000
    assert sent["tools"][0]["name"] == "lookup_order"
    message = completion.choices[0].message
    assert message.content == "hello"
    assert message.tool_calls[0].function.name == "lookup_order"


def test_a_streaming_request_to_a_gpt6_model_gets_the_whole_reply_as_one_chunk(monkeypatch):
    async def fake_aresponses(**request):
        return fake_response()

    monkeypatch.setattr(litellm, "aresponses", fake_aresponses)

    async def collect():
        stream = await OpenAIChatBackend().chat(
            model="openai/gpt-6-luna", messages=[{"role": "user", "content": "hi"}], stream=True
        )
        return [chunk async for chunk in stream]

    chunks = asyncio.run(collect())
    assert len(chunks) == 1
    delta = chunks[0].choices[0].delta
    assert delta.content == "hello"
    assert delta.tool_calls[0].function.arguments == '{"order_id": "A100"}'
