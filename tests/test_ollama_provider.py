import asyncio
import contextlib
import json
import time

import aiohttp
import pytest
from aiohttp import web

import example.ollama_provider as ollama_module
from example.ollama_provider import OllamaProducer


@contextlib.asynccontextmanager
async def fake_ollama(handler):
    """Run a fake Ollama HTTP server on an ephemeral localhost port."""
    app = web.Application()
    app.router.add_post("/api/generate", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        await runner.cleanup()


async def _ndjson_streaming_handler(captured, raw_lines):
    async def handler(request):
        captured["payload"] = await request.json()
        resp = web.StreamResponse(
            status=200,
            headers={"Content-Type": "application/x-ndjson"},
        )
        await resp.prepare(request)
        for raw in raw_lines:
            await resp.write(raw)
            await asyncio.sleep(0)
        await resp.write_eof()
        return resp

    return handler


@pytest.mark.asyncio
async def test_ollama_producer_parses_ndjson_stream_against_local_server():
    captured = {}
    raw_lines = [
        (json.dumps({"response": "Hel", "done": False}) + "\n").encode(),
        (json.dumps({"response": "lo", "done": False}) + "\n").encode(),
        (json.dumps({"response": "", "done": False}) + "\n").encode(),
        (json.dumps({"response": "!", "done": True}) + "\n").encode(),
        # Lines after done must not be emitted.
        (json.dumps({"response": "ignored", "done": False}) + "\n").encode(),
    ]
    handler = await _ndjson_streaming_handler(captured, raw_lines)

    async with fake_ollama(handler) as base_url:
        producer = OllamaProducer(
            model="qwen2.5:3b",
            prompt="say hello",
            base_url=base_url,
        )
        tokens = []

        async def out(token):
            tokens.append(token)

        await producer.run(out=out, cancel_event=asyncio.Event())

    assert tokens == ["Hel", "lo", "!"]
    assert captured["payload"] == {
        "model": "qwen2.5:3b",
        "prompt": "say hello",
        "stream": True,
    }


@pytest.mark.asyncio
async def test_ollama_producer_skips_malformed_json_lines():
    captured = {}
    raw_lines = [
        b"not valid json\n",
        b'{"response": "ok", "done": false}\n',
        b"{broken\n",
        b'{"response": "!", "done": true}\n',
    ]
    handler = await _ndjson_streaming_handler(captured, raw_lines)

    async with fake_ollama(handler) as base_url:
        producer = OllamaProducer(
            model="qwen2.5:3b",
            prompt="hi",
            base_url=base_url,
        )
        tokens = []

        async def out(token):
            tokens.append(token)

        await producer.run(out=out, cancel_event=asyncio.Event())

    assert tokens == ["ok", "!"]


@pytest.mark.asyncio
async def test_ollama_producer_raises_for_http_error_status():
    async def failing_handler(request):
        return web.Response(status=500, text="model exploded")

    async with fake_ollama(failing_handler) as base_url:
        producer = OllamaProducer(
            model="qwen2.5:3b",
            prompt="hi",
            base_url=base_url,
        )

        async def out(token):
            pass

        with pytest.raises(aiohttp.ClientResponseError) as exc:
            await producer.run(out=out, cancel_event=asyncio.Event())
        assert exc.value.status == 500


@pytest.mark.asyncio
async def test_ollama_producer_stops_on_cancel_event_between_chunks():
    async def slow_handler(request):
        resp = web.StreamResponse(status=200)
        await resp.prepare(request)
        try:
            for i in range(1000):
                line = json.dumps({"response": f"t{i}", "done": False}) + "\n"
                await resp.write(line.encode())
                await asyncio.sleep(0.01)
            await resp.write_eof()
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        return resp

    async with fake_ollama(slow_handler) as base_url:
        producer = OllamaProducer(
            model="qwen2.5:3b",
            prompt="hi",
            base_url=base_url,
        )
        tokens = []
        cancel_event = asyncio.Event()

        async def out(token):
            tokens.append(token)
            if len(tokens) == 2:
                cancel_event.set()

        started = time.perf_counter()
        await asyncio.wait_for(
            producer.run(out=out, cancel_event=cancel_event),
            timeout=2.0,
        )
        elapsed = time.perf_counter() - started

    assert tokens == ["t0", "t1"]
    assert elapsed < 0.5


@pytest.mark.asyncio
async def test_ollama_producer_example_main(monkeypatch, capsys):
    seen = {}

    class FakeProducer:
        def __init__(self, *, model, prompt, base_url="http://localhost:11434"):
            seen["model"] = model
            seen["prompt"] = prompt

        async def run(self, *, out, cancel_event):
            await out("demo-token")

    monkeypatch.setattr(ollama_module, "OllamaProducer", FakeProducer)
    await ollama_module.main()
    captured = capsys.readouterr()
    assert "Received token: demo-token" in captured.out
    assert seen["prompt"] == "test"
    assert seen["model"]  # non-empty default model
