"""End-to-end cancellation latency over real HTTP: client disconnect -> producer halted.

Runs the actual example.app FastAPI application under uvicorn, but replaces the
OllamaProducer class with a deterministic controlled producer (so 200+ trials
are feasible and producer halt time is observable) and redirects the receipt
sink to a temp file so the repository receipts file is not modified.

Run from the repository root:
    python benchmarks/bench_http_disconnect.py --trials 250
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
import sys
sys.path.insert(0, str(ROOT))

import aiohttp  # noqa: E402
import uvicorn  # noqa: E402

import example.app as app_module  # noqa: E402
from stream_guard.receipt_sink import ReceiptSink  # noqa: E402


class ControlledOllamaProducer:
    """Drop-in replacement for example.ollama_provider.OllamaProducer."""

    last_instance = None

    def __init__(self, *, model, prompt, base_url="http://127.0.0.1:11434"):
        self.model = model
        self.prompt = prompt
        self.base_url = base_url
        self.generated = 0
        self.halted_at = None
        ControlledOllamaProducer.last_instance = self

    async def run(self, *, out, cancel_event):
        i = 0
        try:
            while not cancel_event.is_set():
                await out(f"token-{i}")
                self.generated += 1
                i += 1
                await asyncio.sleep(0.010)
        finally:
            self.halted_at = time.perf_counter()


def percentile(values, p):
    s = sorted(values)
    k = (len(s) - 1) * p
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return s[f] + (s[c] - s[f]) * (k - f)


async def run_trials(n: int, url: str):
    latencies = []
    failures = 0
    delivered_chunks = []
    for i in range(n):
        timeout = aiohttp.ClientTimeout(total=10)
        connector = aiohttp.TCPConnector(force_close=True)
        async with aiohttp.ClientSession(timeout=timeout, connector=connector) as sess:
            resp = await sess.get(url)
            if resp.status != 200:
                failures += 1
                resp.close()
                await asyncio.sleep(0.01)
                continue
            first = await resp.content.readany()
            if not first:
                failures += 1
                resp.close()
                await asyncio.sleep(0.01)
                continue
            producer = ControlledOllamaProducer.last_instance
            t_close = time.perf_counter()
            resp.close()
        # wait up to 2.5s for this trial's producer to actually halt
        deadline = t_close + 2.5
        while producer.halted_at is None and time.perf_counter() < deadline:
            await asyncio.sleep(0.001)
        if producer.halted_at is None:
            failures += 1
        else:
            latencies.append((producer.halted_at - t_close) * 1000.0)
            delivered_chunks.append(producer.generated)
        # let server finish session cleanup / receipt persistence before next trial
        await asyncio.sleep(0.010)

    s = sorted(latencies)
    return {
        "n_requested": n,
        "n_measured": len(latencies),
        "failures": failures,
        "p50_ms": round(percentile(s, 0.50), 4),
        "p95_ms": round(percentile(s, 0.95), 4),
        "p99_ms": round(percentile(s, 0.99), 4),
        "min_ms": round(min(s), 4),
        "max_ms": round(max(s), 4),
        "mean_ms": round(statistics.fmean(s), 4),
        "producer_tokens_generated_at_halt_mean": round(statistics.fmean(delivered_chunks), 2),
        "producer_tokens_generated_at_halt_min": min(delivered_chunks),
        "producer_tokens_generated_at_halt_max": max(delivered_chunks),
        "environment": "real example.app FastAPI route/uvicorn/aiohttp TCP; controlled 10ms-cadence producer substituted for OllamaProducer; receipt sink redirected to temp file",
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=250)
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()

    # Avoid touching repo receipts file during the benchmark.
    tmpdir = tempfile.mkdtemp(prefix="sg_bench_")
    app_module.receipt_sink = ReceiptSink(os.path.join(tmpdir, "receipts.jsonl"))
    app_module.OllamaProducer = ControlledOllamaProducer

    config = uvicorn.Config(
        app_module.app,
        host="127.0.0.1",
        port=args.port,
        log_level="warning",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.02)
    if not server.started:
        raise SystemExit("uvicorn failed to start")

    url = f"http://127.0.0.1:{args.port}/stream?prompt=bench&model=fake-model"
    try:
        result = asyncio.run(run_trials(args.trials, url))
    finally:
        server.should_exit = True
        thread.join(timeout=5)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
