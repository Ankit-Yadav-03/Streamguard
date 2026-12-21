import asyncio
import contextlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import aiohttp
import pytest
import uvicorn
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import example.app as app_module
from stream_guard.receipt_sink import ReceiptSink


@contextlib.asynccontextmanager
async def run_app_server():
    """Run the real FastAPI app under uvicorn on an ephemeral local port."""
    config = uvicorn.Config(
        app_module.app,
        host="127.0.0.1",
        port=0,
        log_level="warning",
        lifespan="off",
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    try:
        deadline = time.monotonic() + 5.0
        while not server.started:
            if task.done():
                raise RuntimeError("uvicorn server failed to start")
            if time.monotonic() > deadline:
                raise TimeoutError("uvicorn server did not start")
            await asyncio.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        try:
            await asyncio.wait_for(task, timeout=5.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@dataclass
class FakeSpec:
    tokens: list[str] = field(default_factory=list)
    delay: float = 0.0
    infinite: bool = False
    error: Optional[Exception] = None


def install_fake_producer(monkeypatch, spec: FakeSpec):
    class FakeOllamaProducer:
        def __init__(self, *, model, prompt, base_url="http://localhost:11434"):
            self.model = model
            self.prompt = prompt
            self.base_url = base_url

        async def run(self, *, out, cancel_event):
            if spec.infinite:
                i = 0
                while not cancel_event.is_set():
                    await out(f"tok{i} ")
                    i += 1
                    await asyncio.sleep(spec.delay or 0.005)
                return
            for token in spec.tokens:
                if cancel_event.is_set():
                    return
                if spec.delay:
                    await asyncio.sleep(spec.delay)
                await out(token)
            if spec.error is not None:
                raise spec.error

    monkeypatch.setattr(app_module, "OllamaProducer", FakeOllamaProducer)


@pytest.fixture
def receipt_path(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "receipts" / "stream_receipts.jsonl"
    monkeypatch.setattr(app_module, "receipt_sink", ReceiptSink(str(path)))
    return path


def read_receipts(path: Path) -> list[dict]:
    if not path.exists():
        return []
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    return [json.loads(ln) for ln in lines]


def wait_for_receipt(path: Path, timeout: float = 3.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        receipts = read_receipts(path)
        if receipts:
            return receipts[-1]
        time.sleep(0.02)
    raise AssertionError(f"no receipt written to {path} within {timeout}s")


# ============================================================
# /metrics and /metrics.json
# ============================================================

def test_metrics_endpoint_exposes_prometheus_text(receipt_path):
    with TestClient(app_module.app) as client:
        response = client.get("/metrics")
    assert response.status_code == 200
    assert "text/plain" in response.headers["content-type"]
    body = response.text
    assert "streams_started_total" in body
    assert "active_streams" in body
    assert "streams_aborted_total" in body
    assert "tokens_committed_total" in body
    assert "tokens_consumed_total" in body


def test_metrics_json_endpoint_exposes_structured_metrics(receipt_path):
    with TestClient(app_module.app) as client:
        response = client.get("/metrics.json")
    assert response.status_code == 200
    payload = response.json()
    assert isinstance(payload, dict)
    for name in (
        "streams_started",
        "active_streams",
        "tokens_committed",
        "tokens_consumed",
    ):
        assert name in payload, f"missing metric {name}"
        metric = payload[name]
        assert set(metric.keys()) == {"help", "type", "samples"}
        assert isinstance(metric["samples"], list) and metric["samples"]
        for sample in metric["samples"]:
            assert set(sample.keys()) == {"name", "labels", "value"}
    # Labeled counter may have no samples until an abort happened.
    assert "streams_aborted" in payload
    assert isinstance(payload["streams_aborted"]["samples"], list)


# ============================================================
# /stream
# ============================================================

def test_stream_endpoint_completes_and_persists_receipt(monkeypatch, receipt_path):
    install_fake_producer(
        monkeypatch, FakeSpec(tokens=["Hello", " ", "world"])
    )
    with TestClient(app_module.app) as client:
        response = client.get("/stream", params={"prompt": "hi"})
    assert response.status_code == 200
    assert response.text == "Hello world"

    receipt = wait_for_receipt(receipt_path)
    assert receipt["cancel_reason"] == "completed"
    assert receipt["produced"] == 3
    assert receipt["committed"] == 3
    assert receipt["consumed"] == 3
    # No max_tokens configured by the endpoint: estimated_prevented is not
    # reported; the documented lower bound field is used instead.
    assert receipt["estimated_prevented"] is None
    assert receipt["prevented_lower_bound"] == 0
    assert receipt["started_at"] <= receipt["finalized_at"]


def test_stream_endpoint_requires_prompt(receipt_path):
    with TestClient(app_module.app) as client:
        response = client.get("/stream")
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_stream_endpoint_disconnect_cancels_and_persists(monkeypatch, receipt_path):
    install_fake_producer(monkeypatch, FakeSpec(infinite=True, delay=0.005))
    async with run_app_server() as base_url:
        async with aiohttp.ClientSession() as session:
            response = await session.get(
                f"{base_url}/stream", params={"prompt": "hi"}
            )
            assert response.status == 200
            first = await asyncio.wait_for(response.content.readany(), timeout=2.0)
            assert first
            # Force-drop the TCP connection mid-stream.
            response.close()

        receipt = None
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            receipts = read_receipts(receipt_path)
            if receipts:
                receipt = receipts[-1]
                break
            await asyncio.sleep(0.02)

    assert receipt is not None, "disconnect receipt was not persisted"
    assert receipt["cancel_reason"] in (
        "client_disconnected",
        "transport_cancelled",
    )
    assert receipt["cancel_category"] == "user"
    assert receipt["produced"] >= receipt["committed"] >= receipt["consumed"]


# ============================================================
# /ws
# ============================================================

def test_ws_endpoint_streams_tokens_and_persists_receipt(monkeypatch, receipt_path):
    install_fake_producer(
        monkeypatch, FakeSpec(tokens=["Hello", " ", "world"])
    )
    chunks = []
    with TestClient(app_module.app) as client:
        with client.websocket_connect("/ws?prompt=hi") as websocket:
            try:
                while True:
                    chunks.append(websocket.receive_text())
            except WebSocketDisconnect:
                pass

    assert "".join(chunks) == "Hello world"
    receipt = wait_for_receipt(receipt_path)
    assert receipt["cancel_reason"] == "completed"
    assert receipt["produced"] == 3
    assert receipt["consumed"] == 3


def test_ws_endpoint_missing_prompt_closes_1008(receipt_path):
    with TestClient(app_module.app) as client:
        with client.websocket_connect("/ws") as websocket:
            with pytest.raises(WebSocketDisconnect) as exc:
                websocket.receive_text()
    assert exc.value.code == 1008
    assert read_receipts(receipt_path) == []


def test_ws_endpoint_disconnect_cancels_and_persists(monkeypatch, receipt_path):
    install_fake_producer(monkeypatch, FakeSpec(infinite=True, delay=0.005))
    with TestClient(app_module.app) as client:
        with client.websocket_connect("/ws?prompt=hi") as websocket:
            first = websocket.receive_text()
            assert first.startswith("tok")
        # Exiting closes the websocket; wait for the server to finalize.
        deadline = time.time() + 3.0
        receipts = []
        while time.time() < deadline:
            receipts = read_receipts(receipt_path)
            if receipts:
                break
            time.sleep(0.02)
    assert receipts, "disconnect receipt was not persisted"
    receipt = receipts[-1]
    assert receipt["cancel_reason"] in (
        "client_disconnected",
        "transport_cancelled",
    )
    assert receipt["cancel_category"] == "user"
    assert receipt["produced"] >= receipt["committed"] >= receipt["consumed"]
