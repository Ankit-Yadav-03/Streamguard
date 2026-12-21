"""Measured benchmarks for the StreamGuard core runtime.

Run from the repository root:
    python benchmarks/bench_core.py latency
    python benchmarks/bench_core.py tokens
    python benchmarks/bench_core.py buffer
    python benchmarks/bench_core.py concurrency --streams 50 --tokens 200

Every number printed by this script is measured at runtime. No simulated
values are substituted for measurements; simulated clients/producers are
explicitly the workload being measured.
"""
from __future__ import annotations

import argparse
import asyncio
import ctypes
import ctypes.wintypes as wt
import gc
import json
import os
import random
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from stream_guard.chunk_writer import ChunkWriter  # noqa: E402
from stream_guard.producer import ProducerToken  # noqa: E402
from stream_guard.receipt import CancelCategory  # noqa: E402
from stream_guard.session import StreamSession  # noqa: E402


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def percentile(values: list[float], p: float) -> float:
    s = sorted(values)
    if not s:
        raise ValueError("no values")
    k = (len(s) - 1) * p
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return s[f] + (s[c] - s[f]) * (k - f)


def summarize(values: list[float]) -> dict:
    return {
        "n": len(values),
        "min_ms": round(min(values), 4),
        "p50_ms": round(percentile(values, 0.50), 4),
        "p95_ms": round(percentile(values, 0.95), 4),
        "p99_ms": round(percentile(values, 0.99), 4),
        "max_ms": round(max(values), 4),
        "mean_ms": round(statistics.fmean(values), 4),
    }


if os.name == "nt":
    class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("cb", wt.DWORD),
            ("PageFaultCount", wt.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    _psapi = ctypes.WinDLL("psapi")
    _kernel32 = ctypes.WinDLL("kernel32")
    _GetProcessMemoryInfo = _psapi.GetProcessMemoryInfo
    _GetProcessMemoryInfo.argtypes = [
        wt.HANDLE,
        ctypes.POINTER(_PROCESS_MEMORY_COUNTERS),
        wt.DWORD,
    ]
    _GetProcessMemoryInfo.restype = wt.BOOL
    _GetCurrentProcess = _kernel32.GetCurrentProcess
    _GetCurrentProcess.restype = wt.HANDLE

    def memory_bytes() -> tuple[int, int]:
        pmc = _PROCESS_MEMORY_COUNTERS()
        pmc.cb = ctypes.sizeof(pmc)
        ok = _GetProcessMemoryInfo(
            _GetCurrentProcess(), ctypes.byref(pmc), pmc.cb
        )
        if not ok:
            raise OSError("GetProcessMemoryInfo failed")
        return int(pmc.WorkingSetSize), int(pmc.PeakWorkingSetSize)
else:  # pragma: no cover
    def memory_bytes() -> tuple[int, int]:
        raise RuntimeError("RSS helper implemented for Windows only")


# ---------------------------------------------------------------------------
# 1. cancellation latency
# ---------------------------------------------------------------------------

class TimedProducer:
    """Cooperative producer that checks cancel_event before each token.

    It sleeps `interval` between tokens, emulating model inter-token time.
    `halted_at` is set when producer.run actually exits.
    """

    def __init__(self, interval: float, total: int | None = None):
        self.interval = interval
        self.total = total
        self.generated = 0
        self.halted_at: float | None = None

    async def run(self, *, out, cancel_event: asyncio.Event):
        i = 0
        try:
            while not cancel_event.is_set():
                if self.total is not None and i >= self.total:
                    return
                await out(f"token-{i}")
                self.generated += 1
                i += 1
                await asyncio.sleep(self.interval)
        finally:
            self.halted_at = time.perf_counter()


class NonCooperativeProducer:
    """Producer that ignores cancel_event, like a misbehaving/blocked upstream."""

    def __init__(self):
        self.generated = 0
        self.halted_at: float | None = None

    async def run(self, *, out, cancel_event: asyncio.Event):
        i = 0
        try:
            while True:
                await out(f"token-{i}")
                self.generated += 1
                i += 1
                await asyncio.sleep(0)
        finally:
            self.halted_at = time.perf_counter()


async def _cancel_trial(producer, cancel_delay: float) -> dict:
    session = StreamSession(
        producer=producer,
        writer=ChunkWriter(asyncio.Queue()),
        speculative_buffer_limit=4,
        max_inflight_commits=8,
        timeout_seconds=None,
    )
    session.start()
    await asyncio.sleep(cancel_delay)

    cancel_called_at = time.perf_counter()
    session.cancel(
        reason="client_disconnected",
        category=CancelCategory.USER,
    )

    halted_before_shutdown = False
    try:
        await asyncio.wait_for(
            asyncio.shield(session._producer_task), timeout=1.0
        )
        halted_before_shutdown = True
    except asyncio.TimeoutError:
        halted_before_shutdown = False

    latency_ms = None
    if producer.halted_at is not None:
        latency_ms = (producer.halted_at - cancel_called_at) * 1000.0

    receipt = await session.shutdown()
    await asyncio.sleep(0)
    return {
        "latency_ms": latency_ms,
        "halted_before_shutdown": halted_before_shutdown,
        "receipt_consumed": receipt.consumed,
        "receipt_produced": receipt.produced,
    }


async def bench_cancellation() -> dict:
    random.seed(20261221)
    out: dict = {"cancel_signal": "StreamSession.cancel(reason='client_disconnected', category=USER) -- same call as example/app.py:88"}

    # --- cooperative 10ms token cadence, 500 trials ---
    for _ in range(10):
        await _cancel_trial(TimedProducer(0.010), 0.010)
    latencies = []
    for _ in range(500):
        p = TimedProducer(0.010)
        r = await _cancel_trial(p, random.uniform(0.005, 0.050))
        latencies.append(r["latency_ms"])
    out["cooperative_10ms_cadence"] = summarize(latencies)

    # --- cooperative 100ms token cadence, 200 trials ---
    latencies_slow = []
    for _ in range(200):
        p = TimedProducer(0.100)
        r = await _cancel_trial(p, random.uniform(0.020, 0.120))
        latencies_slow.append(r["latency_ms"])
    out["cooperative_100ms_cadence"] = summarize(latencies_slow)

    # --- non-cooperative producer, 200 trials, 20ms observation window ---
    halted_count = 0
    post_cancel_tokens = []
    shutdown_latencies = []
    for _ in range(200):
        p = NonCooperativeProducer()
        session = StreamSession(
            producer=p,
            writer=ChunkWriter(asyncio.Queue()),
            speculative_buffer_limit=4,
            max_inflight_commits=8,
            timeout_seconds=None,
        )
        session.start()
        await asyncio.sleep(0.010)
        at_cancel = time.perf_counter()
        gen_at_cancel = p.generated
        session.cancel(
            reason="client_disconnected",
            category=CancelCategory.USER,
        )
        await asyncio.sleep(0.020)
        if p.halted_at is not None:
            halted_count += 1
        post_cancel_tokens.append(p.generated - gen_at_cancel)
        await session.shutdown()
        await asyncio.sleep(0.005)
        if p.halted_at is not None:
            shutdown_latencies.append((p.halted_at - at_cancel) * 1000.0)
    out["non_cooperative_ignore_cancel"] = {
        "n": 200,
        "observation_window_ms": 20.0,
        "halted_without_shutdown": halted_count,
        "post_cancel_tokens_generated_mean": round(
            statistics.fmean(post_cancel_tokens), 3
        ),
        "post_cancel_tokens_generated_min": min(post_cancel_tokens),
        "post_cancel_tokens_generated_max": max(post_cancel_tokens),
        "halt_latency_after_shutdown_ms": summarize(shutdown_latencies),
    }
    return out


# ---------------------------------------------------------------------------
# 2. tokens prevented on abort
# ---------------------------------------------------------------------------

class PlannedProducer:
    def __init__(self, total: int, interval: float, token: str = "token"):
        self.total = total
        self.interval = interval
        self.token = token
        self.generated = 0

    async def run(self, *, out, cancel_event: asyncio.Event):
        for i in range(self.total):
            if cancel_event.is_set():
                return
            await out(f"{self.token}-{i}")
            self.generated += 1
            await asyncio.sleep(self.interval)


async def _token_trial(total: int, interval: float, abort_after: int, read_delay: float) -> dict:
    producer = PlannedProducer(total=total, interval=interval)
    session = StreamSession(
        producer=producer,
        writer=ChunkWriter(asyncio.Queue()),
        speculative_buffer_limit=8,
        max_inflight_commits=16,
        timeout_seconds=None,
        max_tokens=total,
    )
    session.start()
    handle = session.handle
    delivered = 0
    while delivered < abort_after:
        tok = await handle.read()
        if tok is None:
            break
        delivered += 1
        if read_delay:
            await asyncio.sleep(read_delay)

    cancel_called_at = time.perf_counter()
    session.cancel(reason="client_disconnected", category=CancelCategory.USER)
    try:
        await asyncio.wait_for(
            asyncio.shield(session._producer_task), timeout=max(1.0, interval * 4)
        )
    except asyncio.TimeoutError:
        pass
    halt_ms = (time.perf_counter() - cancel_called_at) * 1000.0
    receipt = await session.shutdown()
    return {
        "delivered": delivered,
        "generated": producer.generated,
        "prevented": total - producer.generated,
        "prevented_pct": round((total - producer.generated) / total * 100.0, 2),
        "halt_ms": round(halt_ms, 3),
        "receipt_produced": receipt.produced,
        "receipt_committed": receipt.committed,
        "receipt_consumed": receipt.consumed,
        "receipt_estimated_prevented": receipt.estimated_prevented,
        "receipt_cancel_reason": receipt.cancel_reason,
    }


async def bench_tokens() -> dict:
    total = 200
    interval = 0.005
    out: dict = {
        "baseline_definition": "Uncontrolled producer emits a full 200-token response (1 token / 5 ms = ~1.0 s) even after client disconnect; baseline token count is measured by running the producer to completion.",
        "total_tokens_baseline": total,
        "producer_interval_ms": interval * 1000,
    }

    # measured uncontrolled baseline
    base_runs = []
    for _ in range(3):
        p = PlannedProducer(total=total, interval=interval)
        t0 = time.perf_counter()
        await p.run(out=lambda t: asyncio.sleep(0), cancel_event=asyncio.Event())
        # out returns coroutine; await properly:
        base_runs.append({"generated": p.generated, "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2)})
    out["measured_uncontrolled_baseline"] = base_runs

    # fast consumer abort points
    fast_points = [20, 50, 100, 150]
    out["fast_consumer"] = {}
    for k in fast_points:
        trials = [await _token_trial(total, interval, k, read_delay=0.0) for _ in range(3)]
        out["fast_consumer"][f"abort_after_{k}_tokens"] = {
            "trials": trials,
            "mean_generated": round(statistics.fmean(t["generated"] for t in trials), 2),
            "mean_prevented": round(statistics.fmean(t["prevented"] for t in trials), 2),
            "mean_prevented_pct": round(statistics.fmean(t["prevented_pct"] for t in trials), 2),
            "mean_receipt_produced": round(statistics.fmean(t["receipt_produced"] for t in trials), 2),
            "mean_receipt_estimated_prevented": round(statistics.fmean(t["receipt_estimated_prevented"] for t in trials), 2),
        }

    # slow consumer: 20ms per read while producer emits every 5ms
    out["slow_consumer_read_delay_ms"] = 20.0
    out["slow_consumer"] = {}
    for k in [10, 20, 50]:
        trials = [await _token_trial(total, interval, k, read_delay=0.020) for _ in range(3)]
        out["slow_consumer"][f"abort_after_{k}_tokens"] = {
            "trials": trials,
            "mean_generated": round(statistics.fmean(t["generated"] for t in trials), 2),
            "mean_prevented": round(statistics.fmean(t["prevented"] for t in trials), 2),
            "mean_prevented_pct": round(statistics.fmean(t["prevented_pct"] for t in trials), 2),
            "mean_receipt_produced": round(statistics.fmean(t["receipt_produced"] for t in trials), 2),
            "mean_receipt_estimated_prevented": round(statistics.fmean(t["receipt_estimated_prevented"] for t in trials), 2),
        }
    return out


# ---------------------------------------------------------------------------
# 3. peak buffer under slow consumer
# ---------------------------------------------------------------------------

class FastInfiniteProducer:
    def __init__(self, interval: float, token: str):
        self.interval = interval
        self.token = token
        self.generated = 0

    async def run(self, *, out, cancel_event: asyncio.Event):
        i = 0
        while not cancel_event.is_set():
            await out(self.token)
            self.generated += 1
            i += 1
            await asyncio.sleep(self.interval)


def _queue_snapshot(dispatcher, writer, session):
    ev_q = session._producer_event_q
    cq = writer._committed_q
    aq = session._ack_q
    buffer = dispatcher._buffer
    buffer_tokens = len(buffer)
    buffer_bytes = sum(len(t.encode("utf-8")) for t in buffer)
    event_items = list(ev_q._queue)
    event_tokens = sum(1 for e in event_items if isinstance(e, ProducerToken))
    event_bytes = sum(len(e.value.encode("utf-8")) for e in event_items if isinstance(e, ProducerToken))
    committed_items = list(cq._queue)
    committed_tokens = sum(1 for x in committed_items if isinstance(x, str))
    committed_bytes = sum(len(x.encode("utf-8")) for x in committed_items if isinstance(x, str))
    return {
        "buffer_tokens": buffer_tokens,
        "buffer_bytes": buffer_bytes,
        "event_q_tokens": event_tokens,
        "event_q_bytes": event_bytes,
        "committed_q_tokens": committed_tokens,
        "committed_q_bytes": committed_bytes,
        "ack_q_items": aq.qsize(),
        "unread_committed": dispatcher._unread_committed,
        "total_payload_bytes": buffer_bytes + event_bytes + committed_bytes,
        "total_tokens_in_memory": buffer_tokens + event_tokens + committed_tokens,
    }


async def bench_buffer() -> dict:
    spec_limit = 8
    max_inflight = 16
    token = "x" * 100
    producer = FastInfiniteProducer(interval=0.0, token=token)
    writer = ChunkWriter(asyncio.Queue())
    session = StreamSession(
        producer=producer,
        writer=writer,
        speculative_buffer_limit=spec_limit,
        max_inflight_commits=max_inflight,
        timeout_seconds=None,
    )
    session.start()
    dispatcher = session._dispatcher
    handle = session.handle
    duration = 0.5
    samples = []
    stop = asyncio.Event()
    consumed = 0

    async def sampler():
        while not stop.is_set():
            samples.append(_queue_snapshot(dispatcher, writer, session))
            await asyncio.sleep(0.002)

    async def slow_consumer():
        nonlocal consumed
        while not stop.is_set():
            tok = await handle.read()
            consumed += 1
            await asyncio.sleep(0.020)

    sampler_task = asyncio.create_task(sampler())
    consumer_task = asyncio.create_task(slow_consumer())
    t0 = time.perf_counter()
    await asyncio.sleep(duration)
    samples.append(_queue_snapshot(dispatcher, writer, session))
    final_pre_cancel = samples[-1]
    stop.set()
    consumer_task.cancel()
    sampler_task.cancel()
    try:
        await consumer_task
    except (asyncio.CancelledError, Exception):
        pass
    try:
        await sampler_task
    except (asyncio.CancelledError, Exception):
        pass
    session.cancel(reason="client_disconnected", category=CancelCategory.USER)
    receipt = await session.shutdown()
    elapsed = time.perf_counter() - t0

    peak = {
        "buffer_tokens": max(s["buffer_tokens"] for s in samples),
        "buffer_bytes": max(s["buffer_bytes"] for s in samples),
        "event_q_tokens": max(s["event_q_tokens"] for s in samples),
        "event_q_bytes": max(s["event_q_bytes"] for s in samples),
        "committed_q_tokens": max(s["committed_q_tokens"] for s in samples),
        "committed_q_bytes": max(s["committed_q_bytes"] for s in samples),
        "total_payload_bytes": max(s["total_payload_bytes"] for s in samples),
        "total_tokens_in_memory": max(s["total_tokens_in_memory"] for s in samples),
    }
    samples_over_limit = sum(1 for s in samples if s["buffer_tokens"] > spec_limit)
    return {
        "config": {
            "speculative_buffer_limit_tokens": spec_limit,
            "max_inflight_commits": max_inflight,
            "token_payload_bytes": len(token.encode("utf-8")),
            "producer_interval_ms": 0.0,
            "slow_consumer_read_delay_ms": 20.0,
            "duration_s": duration,
            "code_configured_byte_bound": session._dispatcher._max_buffer_bytes,
        },
        "elapsed_s": round(elapsed, 4),
        "producer_generated_tokens": producer.generated,
        "consumer_delivered_tokens": consumed,
        "samples_taken": len(samples),
        "samples_buffer_over_spec_limit": samples_over_limit,
        "peak": peak,
        "final_pre_cancel": final_pre_cancel,
        "receipt_produced": receipt.produced,
        "receipt_committed": receipt.committed,
        "receipt_consumed": receipt.consumed,
        "receipt_estimated_prevented": receipt.estimated_prevented,
        "bound_exceeded": peak["buffer_tokens"] > spec_limit,
        "peak_buffer_tokens_vs_limit_ratio": round(peak["buffer_tokens"] / spec_limit, 2),
    }


# ---------------------------------------------------------------------------
# 4. concurrency
# ---------------------------------------------------------------------------

class FiniteProducer:
    def __init__(self, count: int):
        self.count = count

    async def run(self, *, out, cancel_event: asyncio.Event):
        for i in range(self.count):
            if cancel_event.is_set():
                return
            await out(f"token-{i}")
            await asyncio.sleep(0)


async def _run_concurrency(streams: int, tokens_per_stream: int) -> dict:
    from stream_guard.observability.metrics import active_streams

    # warm-up one small stream so imports / metric registration are excluded
    async def warmup():
        s = StreamSession(
            producer=FiniteProducer(10),
            writer=ChunkWriter(asyncio.Queue()),
            speculative_buffer_limit=4,
            max_inflight_commits=8,
            timeout_seconds=None,
        )
        s.start()
        h = s.handle
        while True:
            tok = await h.read()
            if tok is None:
                break
        await s.shutdown()

    await warmup()
    await asyncio.sleep(0.05)
    gc.collect()
    rss_before, _ = memory_bytes()

    sessions = []
    for _ in range(streams):
        sessions.append(
            StreamSession(
                producer=FiniteProducer(tokens_per_stream),
                writer=ChunkWriter(asyncio.Queue()),
                speculative_buffer_limit=4,
                max_inflight_commits=8,
                timeout_seconds=None,
            )
        )

    t0 = time.perf_counter()
    for s in sessions:
        s.start()

    async def consume(session: StreamSession):
        h = session.handle
        received = 0
        while True:
            tok = await h.read()
            if tok is None:
                break
            received += 1
        receipt = await session.shutdown()
        return received, receipt

    tasks = [asyncio.create_task(consume(s)) for s in sessions]
    results = await asyncio.gather(*tasks)
    elapsed = time.perf_counter() - t0
    await asyncio.sleep(0.05)
    gc.collect()
    rss_after, peak_rss = memory_bytes()

    current = asyncio.current_task()
    pending = [t for t in asyncio.all_tasks() if t is not current and not t.done()]
    completed_ok = sum(
        1
        for received, receipt in results
        if received == tokens_per_stream
        and receipt.cancel_reason == "completed"
        and receipt.consumed == tokens_per_stream
        and receipt.produced >= receipt.committed >= receipt.consumed
    )
    gauge = active_streams._value.get()
    return {
        "streams": streams,
        "tokens_per_stream": tokens_per_stream,
        "elapsed_s": round(elapsed, 4),
        "total_tokens": streams * tokens_per_stream,
        "throughput_tokens_per_s": round(streams * tokens_per_stream / elapsed, 1),
        "throughput_streams_per_s": round(streams / elapsed, 2),
        "streams_completed_ok": completed_ok,
        "active_streams_gauge": gauge,
        "leaked_active_streams": gauge,
        "pending_asyncio_tasks_after_settle": len(pending),
        "rss_before_mb": round(rss_before / (1024 * 1024), 2),
        "rss_after_mb": round(rss_after / (1024 * 1024), 2),
        "peak_rss_mb": round(peak_rss / (1024 * 1024), 2),
        "peak_rss_delta_mb": round((peak_rss - rss_before) / (1024 * 1024), 2),
        "peak_rss_delta_kb_per_stream": round((peak_rss - rss_before) / 1024 / streams, 2),
    }


def bench_concurrency(streams: int, tokens: int):
    return asyncio.run(_run_concurrency(streams, tokens))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("latency")
    sub.add_parser("tokens")
    sub.add_parser("buffer")
    p_conc = sub.add_parser("concurrency")
    p_conc.add_argument("--streams", type=int, required=True)
    p_conc.add_argument("--tokens", type=int, default=200)
    args = parser.parse_args()

    if args.cmd == "latency":
        result = asyncio.run(bench_cancellation())
    elif args.cmd == "tokens":
        result = asyncio.run(bench_tokens())
    elif args.cmd == "buffer":
        result = asyncio.run(bench_buffer())
    elif args.cmd == "concurrency":
        result = bench_concurrency(args.streams, args.tokens)
    else:  # pragma: no cover
        raise SystemExit(2)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
