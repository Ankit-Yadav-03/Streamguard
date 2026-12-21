"""Measured overhead benchmark: direct Ollama streaming vs StreamGuard-wrapped Ollama.

Requires a running Ollama at http://127.0.0.1:11434 with the requested model.
Run from the repository root:
    python benchmarks/bench_ollama.py --model qwen2.5:3b --trials 10
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import aiohttp  # noqa: E402

from example.ollama_provider import OllamaProducer  # noqa: E402
from stream_guard.chunk_writer import ChunkWriter  # noqa: E402
from stream_guard.receipt import CancelCategory  # noqa: E402
from stream_guard.session import StreamSession  # noqa: E402


def percentile(values, p):
    s = sorted(values)
    k = (len(s) - 1) * p
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return s[f] + (s[c] - s[f]) * (k - f)


def gap_stats(times):
    gaps = [(times[i] - times[i - 1]) * 1000.0 for i in range(1, len(times))]
    if not gaps:
        return {"mean_ms": None, "p50_ms": None, "p95_ms": None, "max_ms": None}
    return {
        "mean_ms": round(statistics.fmean(gaps), 4),
        "p50_ms": round(percentile(gaps, 0.50), 4),
        "p95_ms": round(percentile(gaps, 0.95), 4),
        "max_ms": round(max(gaps), 4),
    }


async def direct_stream(base_url: str, model: str, prompt: str, session: aiohttp.ClientSession):
    payload = {"model": model, "prompt": prompt, "stream": True}
    t0 = time.perf_counter()
    token_times = []
    tokens = []
    async with session.post(f"{base_url}/api/generate", json=payload) as resp:
        resp.raise_for_status()
        async for line in resp.content:
            if not line.strip():
                continue
            data = json.loads(line)
            tok = data.get("response")
            if tok:
                token_times.append(time.perf_counter())
                tokens.append(tok)
            if data.get("done"):
                break
    done_at = time.perf_counter()
    if not token_times:
        raise RuntimeError("direct stream returned no tokens")
    return {
        "ttft_ms": (token_times[0] - t0) * 1000.0,
        "stream_done_ms": (done_at - t0) * 1000.0,
        "tokens": len(tokens),
        "gaps": gap_stats(token_times),
        "text": "".join(tokens),
    }


async def guarded_stream(
    base_url: str,
    model: str,
    prompt: str,
    spec_limit: int,
    max_inflight: int,
):
    producer = OllamaProducer(model=model, prompt=prompt, base_url=base_url)
    session = StreamSession(
        producer=producer,
        writer=ChunkWriter(asyncio.Queue()),
        speculative_buffer_limit=spec_limit,
        max_inflight_commits=max_inflight,
        timeout_seconds=None,
    )
    t0 = time.perf_counter()
    session.start()
    handle = session.handle
    token_times = []
    tokens = []
    eos_at = None
    while True:
        tok = await handle.read()
        if tok is None:
            eos_at = time.perf_counter()
            break
        token_times.append(time.perf_counter())
        tokens.append(tok)
    receipt = await session.shutdown()
    if not token_times:
        raise RuntimeError("guarded stream returned no tokens")
    return {
        "ttft_ms": (token_times[0] - t0) * 1000.0,
        "stream_done_ms": ((eos_at or time.perf_counter()) - t0) * 1000.0,
        "last_token_ms": (token_times[-1] - t0) * 1000.0,
        "tokens": len(tokens),
        "gaps": gap_stats(token_times),
        "text": "".join(tokens),
        "receipt": {
            "cancel_reason": receipt.cancel_reason,
            "produced": receipt.produced,
            "committed": receipt.committed,
            "consumed": receipt.consumed,
            "estimated_prevented": receipt.estimated_prevented,
        },
    }


def aggregate(runs, key_path):
    vals = []
    for r in runs:
        cur = r
        for k in key_path:
            cur = cur[k]
        if cur is not None:
            vals.append(cur)
    return {
        "median": round(statistics.median(vals), 4),
        "mean": round(statistics.fmean(vals), 4),
        "min": round(min(vals), 4),
        "max": round(max(vals), 4),
    }


async def main(model: str, trials: int, prompt: str, base_url: str):
    timeout = aiohttp.ClientTimeout(total=None)
    async with aiohttp.ClientSession(timeout=timeout) as http:
        # queue a tiny non-stream request to force model load
        async with http.post(
            f"{base_url}/api/generate",
            json={"model": model, "prompt": "say ok", "stream": False, "options": {"num_predict": 2}},
        ) as r:
            await r.read()
            r.raise_for_status()

        direct_runs = []
        guarded_spec8_runs = []
        guarded_spec1_runs = []
        for i in range(trials):
            # Alternate order to reduce warm-up / ordering bias.
            if i % 2 == 0:
                d = await direct_stream(base_url, model, prompt, http)
                g8 = await guarded_stream(base_url, model, prompt, spec_limit=8, max_inflight=16)
                g1 = await guarded_stream(base_url, model, prompt, spec_limit=1, max_inflight=16)
            else:
                g1 = await guarded_stream(base_url, model, prompt, spec_limit=1, max_inflight=16)
                g8 = await guarded_stream(base_url, model, prompt, spec_limit=8, max_inflight=16)
                d = await direct_stream(base_url, model, prompt, http)
            for label, r in (("direct", d), ("spec8", g8), ("spec1", g1)):
                r["trial"] = i
            direct_runs.append(d)
            guarded_spec8_runs.append(g8)
            guarded_spec1_runs.append(g1)

    result = {
        "model": model,
        "base_url": base_url,
        "prompt": prompt,
        "trials": trials,
        "payload_for_direct": {"model": model, "prompt": prompt, "stream": True},
        "configs": {
            "direct": "aiohttp direct POST /api/generate streaming, payload identical to OllamaProducer",
            "streamguard_app_config": "speculative_buffer_limit=8, max_inflight_commits=16 (example/app.py:63-64)",
            "streamguard_low_latency_config": "speculative_buffer_limit=1, max_inflight_commits=16",
        },
        "runs": {
            "direct": direct_runs,
            "streamguard_spec8": guarded_spec8_runs,
            "streamguard_spec1": guarded_spec1_runs,
        },
        "aggregate": {},
    }

    for name, runs in (
        ("direct", direct_runs),
        ("streamguard_spec8", guarded_spec8_runs),
        ("streamguard_spec1", guarded_spec1_runs),
    ):
        result["aggregate"][name] = {
            "ttft_ms": aggregate(runs, ["ttft_ms"]),
            "stream_done_ms": aggregate(runs, ["stream_done_ms"]),
            "tokens": aggregate(runs, ["tokens"]),
            "mean_inter_token_ms": aggregate(runs, ["gaps", "mean_ms"]),
            "p50_inter_token_ms": aggregate(runs, ["gaps", "p50_ms"]),
            "p95_inter_token_ms": aggregate(runs, ["gaps", "p95_ms"]),
        }

    d_ttft = statistics.median(r["ttft_ms"] for r in direct_runs)
    d_gap = statistics.median(r["gaps"]["mean_ms"] for r in direct_runs)
    for name, runs in (
        ("streamguard_spec8", guarded_spec8_runs),
        ("streamguard_spec1", guarded_spec1_runs),
    ):
        g_ttft = statistics.median(r["ttft_ms"] for r in runs)
        g_gap = statistics.median(r["gaps"]["mean_ms"] for r in runs)
        result["aggregate"][name]["overhead_vs_direct"] = {
            "ttft_delta_ms": round(g_ttft - d_ttft, 4),
            "ttft_pct": round((g_ttft / d_ttft - 1.0) * 100.0, 2),
            "mean_inter_token_delta_ms": round(g_gap - d_gap, 4),
            "mean_inter_token_pct": round((g_gap / d_gap - 1.0) * 100.0, 2),
        }

    # Additional: cancellation latency with the real Ollama producer.
    cancel_trials = 30
    cancel_latencies = []
    cancel_tokens_delivered = []
    for i in range(cancel_trials):
        producer = OllamaProducer(
            model=model,
            prompt="Write a long detailed essay about the history of computing.",
            base_url=base_url,
        )
        session = StreamSession(
            producer=producer,
            writer=ChunkWriter(asyncio.Queue()),
            speculative_buffer_limit=8,
            max_inflight_commits=16,
            timeout_seconds=None,
        )
        session.start()
        handle = session.handle
        delivered = 0
        await asyncio.sleep(0.15 + (i % 5) * 0.03)
        # drain any already-delivered tokens in the background is not needed;
        # cancel while model is streaming.
        t0 = time.perf_counter()
        session.cancel(reason="client_disconnected", category=CancelCategory.USER)
        try:
            await asyncio.wait_for(asyncio.shield(session._producer_task), timeout=2.0)
        except asyncio.TimeoutError:
            pass
        cancel_latencies.append((time.perf_counter() - t0) * 1000.0)
        receipt = await session.shutdown()
        cancel_tokens_delivered.append(receipt.consumed)

    result["ollama_cancel_latency"] = {
        "n": cancel_trials,
        "definition": "time from session.cancel(client_disconnected) to OllamaProducer._producer_task completion (upstream aiohttp response closed)",
        "p50_ms": round(percentile(cancel_latencies, 0.50), 3),
        "p95_ms": round(percentile(cancel_latencies, 0.95), 3),
        "p99_ms": round(percentile(cancel_latencies, 0.99), 3),
        "min_ms": round(min(cancel_latencies), 3),
        "max_ms": round(max(cancel_latencies), 3),
        "mean_ms": round(statistics.fmean(cancel_latencies), 3),
    }

    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="qwen2.5:3b")
    ap.add_argument("--trials", type=int, default=10)
    ap.add_argument("--prompt", default="Write three short sentences about the ocean.")
    ap.add_argument("--base-url", default="http://127.0.0.1:11434")
    a = ap.parse_args()
    asyncio.run(main(a.model, a.trials, a.prompt, a.base_url))
