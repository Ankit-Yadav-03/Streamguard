# StreamGuard — Before/After Metrics, Verification, and Claim Audit

**Measured (After):** 2026-12-21 · **Git commit (benchmarks):** `fd8fc3a` · **Python:** 3.14.0 (host) / 3.11.18 (Docker) · **OS:** Windows 11 (10.0.26300) · **CPU:** Intel i7-13650HX (14 cores / 20 logical) · **RAM:** 15.71 GB · **GPU:** NVIDIA RTX 3050 6 GB · **Ollama:** `qwen2.5:3b` (`http://127.0.0.1:11434`)
**Before baseline:** Git commit `7084eb2` (recorded in prior `RESUME_METRICS.md` and `git show 7084eb2:benchmarks/result_*.json`).
**After artifacts:** `benchmarks/result_{core_latency,core_tokens,core_buffer,http_disconnect,ollama}.json`, `benchmarks/result_core_concurrency_{50,100,200}_run{1,2,3}.json`.

---

## 1. Before / After Metrics Table

| Metric | Before | After | Command | Caveats |
|---|---|---|---|---|
| **Pytest suite** | 21 passed, 0 failed, 0 skipped (2.65 s) | **55 passed, 0 failed, 0 skipped** (8.04 s) | `python -m pytest -q -rA` | Synthetic/local fake HTTP servers used for endpoint and Ollama unit tests. |
| **Coverage (`stream_guard/`)** | 74.38% combined (325/423 stmts, 64/100 branches) | **88% combined** (613 stmts, 55 miss, 200 branches, 42 BrPart) | `python -m coverage run --branch --source=stream_guard,example -m pytest -q` + `coverage report --include="stream_guard/*"` | Branch+statement coverage via `coverage.py`. |
| **Coverage (`example/`)** | 0% (0/144 stmts, 0/24 branches) | **93% combined** (143 stmts, 9 miss, 24 branches, 2 BrPart) | `python -m coverage report --include="example/*"` | `example/app.py` 95%, `example/ollama_provider.py` 90%; fake producer / local aiohttp server used in tests. |
| **Coverage (total `stream_guard + example`)** | 56.30% combined | **89% combined** (756 stmts, 64 miss, 224 branches, 44 BrPart) | `python -m coverage report -m` | Exceeds 85% target across both packages. |
| **Cancel latency: HTTP e2e (n=250)** | p50 **2.35 ms**, p95 **4.84 ms**, p99 **6.29 ms**, mean 2.56 ms, max 11.52 ms; 0 failures; 8 tokens at halt | p50 **0.76 ms**, p95 **1.57 ms**, p99 **1.93 ms**, mean **0.87 ms**, max **2.29 ms**; 0 failures; 8.0 tokens at halt | `python benchmarks/bench_http_disconnect.py --trials 250 --port 8765` | Real `example.app` + uvicorn + aiohttp TCP; controlled 10 ms producer substituted for Ollama; temp receipt sink. |
| **Cancel latency: core 10 ms cadence (n=500)** | p50 **7.21 ms**, p95 **22.73 ms**, p99 **24.95 ms**, mean 8.16 ms, max 25.28 ms | p50 **0.12 ms**, p95 **0.27 ms**, p99 **0.37 ms**, mean **0.14 ms**, max **1.61 ms** | `python benchmarks/bench_core.py latency` | Cooperative producer (`TimedProducer(0.010)`); `ProducerAdapter` now cancels `producer_task` immediately instead of waiting for next token sleep. |
| **Cancel latency: core 100 ms cadence (n=200)** | p50 **47.20 ms**, p95 **107.29 ms**, p99 **113.80 ms** | p50 **0.15 ms**, p95 **0.30 ms**, p99 **0.38 ms**, mean **0.16 ms**, max **0.49 ms** | `python benchmarks/bench_core.py latency` | Cooperative producer (`TimedProducer(0.100)`); task cancellation interrupts `asyncio.sleep(0.1)`. |
| **Cancel latency: non-cooperative producer (n=200)** | **0/200** halted within 20 ms; mean **1,298.09** post-cancel tokens (794–3,356) | **200/200** halted within 20 ms; **0.0** post-cancel tokens (min 0, max 0); halt p50 **0.16 ms**, p95 **0.31 ms**, p99 **0.34 ms**, max **1.00 ms** | `python benchmarks/bench_core.py latency` (`non_cooperative_ignore_cancel`) | `NonCooperativeProducer` ignores `cancel_event` and yields via `await asyncio.sleep(0)`; halted by `ProducerAdapter` cancelling `producer_task`. |
| **Cancel latency: real Ollama `qwen2.5:3b` (n=30)** | p50 **14.14 ms**, p95 **14.58 ms**, p99 **14.78 ms** | p50 **1.16 ms**, p95 **1.59 ms**, p99 **2.88 ms**, mean **1.25 ms**, min **0.82 ms**, max **3.34 ms** | `python benchmarks/bench_ollama.py --model qwen2.5:3b --trials 10` | Time from `session.cancel()` to `_producer_task` completion (closing client aiohttp stream); server-side model decode abort depends on Ollama. |
| **Tokens prevented: fast consumer (200-token cap, abort at 20/50/100/150)** | Prevented **176/144/96/48** (**88.0%/72.0%/48.0%/24.0%**); receipt `estimated_prevented` = **0 / 0 / 0 / 0** | Prevented **176/144/96/48** (**88.0%/72.0%/48.0%/24.0%**); receipt `estimated_prevented` = **176.0 / 144.0 / 96.0 / 48.0** | `python benchmarks/bench_core.py tokens` | Synthetic 200-token `PlannedProducer` (5 ms/token); `max_tokens=200` passed to `StreamSession`. |
| **Tokens prevented: slow consumer (20 ms/read, abort at 10/20/50)** | Prevented **172.33/151.67/91.67** (**86.17%/75.83%/45.83%**); receipt `estimated_prevented` = **3.67 / 12.33 / 42.33** | Prevented **173.0/152.33/118.0** (**86.5%/76.17%/59.0%**); receipt `estimated_prevented` = **173.0 / 152.33 / 117.0** | `python benchmarks/bench_core.py tokens` (`slow_consumer`) | Backpressure slows producer to consumer cadence, increasing prevented tokens at abort=50 and fixing receipt `estimated_prevented`. |
| **Peak buffer (`spec_limit=8`, `max_inflight=16`, 100-B tokens)** | `_buffer` **7,345 tokens / 734,500 B** (**918.12×** limit); 149/150 samples over limit; total in-memory **7,362 tokens / 736,200 B** | `_buffer` **8 tokens / 800 B** (**1.0×** limit); **0/60** samples over limit; `event_q` 8 tokens (800 B); `committed_q` 16 tokens (1,600 B); total in-memory **32 tokens / 3,200 B** | `python benchmarks/bench_core.py buffer` | 0 ms `FastInfiniteProducer` vs 20 ms/read slow consumer over 0.5 s; `max_buffer_bytes=1,000,000` (1-token byte overshoot documented). |
| **Concurrency: 50 × 200 tokens (3 runs)** | Median **17,691.6 tok/s** (0.565 s); peak RSS delta **1.01 MB**; 50/50 OK; gauge 0.0; 0 pending tasks | Median **88,967.6 tok/s** (0.1124 s); runs: 83,113.3 / 89,198.3 / 88,967.6; peak RSS delta median **1.98 MB**; 50/50 OK; gauge 0.0; 0 pending tasks | `python benchmarks/bench_core.py concurrency --streams 50 --tokens 200` (×3) | Synthetic `FiniteProducer` on single event loop; throughput gain reflects `cancellable_get` queue-nonempty fast path and batched commits. |
| **Concurrency: 100 × 200 tokens (3 runs)** | Median **17,679.1 tok/s** (1.131 s); peak RSS delta **2.29 MB**; 100/100 OK; gauge 0.0; 0 pending tasks | Median **81,920.5 tok/s** (0.2441 s); runs: 83,785.6 / 80,458.7 / 81,920.5; peak RSS delta median **3.65 MB**; 100/100 OK; gauge 0.0; 0 pending tasks | `python benchmarks/bench_core.py concurrency --streams 100 --tokens 200` (×3) | Same as above. |
| **Concurrency: 200 × 200 tokens (3 runs)** | Median **16,009.8 tok/s** (2.499 s); peak RSS delta **4.52 MB**; 200/200 OK; gauge 0.0; 0 pending tasks | Median **78,901.5 tok/s** (0.5070 s); runs: 73,296.3 / 84,139.0 / 78,901.5; peak RSS delta median **7.45 MB**; 200/200 OK; gauge 0.0; 0 pending tasks | `python benchmarks/bench_core.py concurrency --streams 200 --tokens 200` (×3) | Same as above. |
| **Ollama overhead: TTFT (`qwen2.5:3b`, 10 trials)** | Direct **45.92 ms**; `spec8` **143.55 ms** (+97.63 ms / +212.61%); `spec1` **45.75 ms** (−0.17 ms / −0.36%) | Direct **63.46 ms**; `spec8` **161.70 ms** (**+98.24 ms / +154.79%**); `spec1` **60.38 ms** (**−3.08 ms / −4.85%**) | `python benchmarks/bench_ollama.py --model qwen2.5:3b --trials 10` | Alternating order, same prompt; `spec8` batching adds ~7 token intervals to TTFT; `spec1` delta within GPU jitter. |
| **Ollama overhead: per-token gap (`qwen2.5:3b`, 10 trials)** | Direct **14.048 ms**; `spec8` **12.556 ms** (batching artifact); `spec1` **14.051 ms** (+0.0024 ms / +0.02%) | Direct **13.757 ms**; `spec8` **12.184 ms** (batching artifact: p50 0.0066 ms, p95 109.54 ms / 8 tokens); `spec1` **13.696 ms** (−0.061 ms / −0.44%) | `python benchmarks/bench_ollama.py --model qwen2.5:3b --trials 10` | `spec8` negative mean gap is a batch-release artifact, not a speedup; `spec1` overhead is negligible within jitter. |
| **Double-cancel metric integrity** | `active_streams` = **−1.0**; `streams_aborted_total` = **2.0** | `active_streams` = **0.0** (returns to baseline); `streams_aborted_total` increments **+1.0** once | `pytest tests/test_metrics.py -q` | State guard runs before metric updates in `session.py:181-194`. |
| **`signal_disconnect()` behavior** | Session remained `RUNNING`; gauge stayed `1.0`; blocked `handle.read()` hung >300 ms | Session transitions to `ABORTED`, finalizes receipt, updates gauge, and wakes blocked `handle.read()` with `CancelledError` | `pytest tests/test_signal_disconnect.py -q` | Verified both with blocked `read()` and idle producer. |
| **Docker build & `/metrics`** | Daemon unreachable (`npipe` failed); image never built or run | **Built & verified**: `docker build -f docker/Dockerfile -t streamguard:test .` + `docker run` + `curl /metrics` **HTTP 200** (2,975 B) and `/metrics.json` **HTTP 200** (3,210 B) | `docker desktop start; docker build -f docker/Dockerfile -t streamguard:test .; docker run -d --rm -p 18000:8000 streamguard:test; curl.exe -sS -i http://127.0.0.1:18000/metrics` | Container ran Python 3.11.18 on Linux; host tests ran on Python 3.14.0 on Windows. |

---

## 2. Final Test & Coverage Summary

* **Command:** `python -m coverage run --branch --source=stream_guard,example -m pytest -q -rA`
* **Tests:** **55 passed, 0 failed, 0 skipped, 0 xfailed** in **8.04 s**
* **Coverage:**
  * `stream_guard/`: **88%** (613 statements, 55 missed, 200 branches, 42 partial)
  * `example/`: **93%** (143 statements, 9 missed, 24 branches, 2 partial)
  * Combined (`stream_guard` + `example`): **89%** (756 statements, 64 missed, 224 branches, 44 partial)

---

## 3. Claim Audit (with `file:line` Evidence)

### Bullet 1
> Built an asyncio control layer between an LLM and its client: a client disconnect propagates cancellation to the producer and halts generation (p50 2.3 ms, p95 4.8 ms, p99 6.3 ms over 250 disconnect trials against a controlled producer).

* **Verdict:** **PARTIALLY TRUE** — the mechanism is **TRUE**, while the parenthetical latencies reflect the pre-fix baseline rather than the current measured **p50 0.76 ms, p95 1.57 ms, p99 1.93 ms**.
* **Evidence:**
  * Asyncio control layer: `stream_guard/session.py:29-120` (`StreamSession`), `stream_guard/producer.py:48-133` (`ProducerAdapter`), `stream_guard/dispatcher.py:44-141` (`Dispatcher`), `stream_guard/handle.py:45-165` (`StreamHandle`), `stream_guard/chunk_writer.py:6-141` (`ChunkWriter`).
  * Client disconnect propagation: `example/app.py:80-108` (`/stream` `request.is_disconnected()` & `CancelledError`), `example/app.py:169-192` (`/ws` `WebSocketDisconnect` & `CancelledError`), `stream_guard/handle.py:153-165` (`signal_disconnect`), `stream_guard/session.py:181-194` (`_abort`).
  * Producer task cancellation: `stream_guard/producer.py:83-102` cancels and awaits `producer_task`; verified in `tests/test_cancellation.py:158-193` and `benchmarks/result_core_latency.json` (200/200 non-cooperative producers halted with 0 post-cancel tokens).
  * Measured HTTP e2e disconnect latency (`benchmarks/bench_http_disconnect.py:66-103`, `benchmarks/result_http_disconnect.json`): n=250, 0 failures, **p50 0.7626 ms, p95 1.5692 ms, p99 1.9318 ms**, mean 0.8722 ms, max 2.2877 ms, 8.0 tokens generated at halt.

### Bullet 2
> Cut wasted token spend on aborted streams: in a synthetic 200-token benchmark, aborting after 20/50/100/150 tokens prevented 88%/72%/48%/24% of generation.

* **Verdict:** **TRUE** (for the stated synthetic 200-token benchmark).
* **Evidence:**
  * `benchmarks/bench_core.py:259-364` (`bench_tokens`, `total=200`, `interval=0.005`, `max_tokens=200`).
  * `benchmarks/result_core_tokens.json` (`fast_consumer`): aborting after 20/50/100/150 delivered tokens halted generation at 24/56/104/152 tokens, preventing **176/144/96/48** tokens = **88.0% / 72.0% / 48.0% / 24.0%** across 3/3 trials each.
  * Receipts (`stream_guard/receipt.py:13-53`, `stream_guard/session.py:234-252`) report `estimated_prevented = 176.0 / 144.0 / 96.0 / 48.0` when `max_tokens=200` is provided (`tests/test_receipts.py:45-118`).

### Bullet 3
> Enforced bounded buffering with explicit backpressure: under a slow consumer, peak buffer stayed at `8` tokens against a limit of `8`.

* **Verdict (with `[X] = 8`, `[Y] = 8`):** **TRUE**.
* **Evidence:**
  * Bounded event queue (`stream_guard/session.py:66`, `maxsize=speculative_buffer_limit`) blocks the producer in `_run_producer` via `await self._producer_event_q.put(event)` (`stream_guard/session.py:128-130`).
  * Bounded `ChunkWriter._committed_q` (`stream_guard/session.py:74`, `stream_guard/chunk_writer.py:39-57`, `maxsize=max_inflight_commits`) blocks downstream writes in `write_committed` (`stream_guard/chunk_writer.py:75-131`).
  * Bounded `Dispatcher._buffer` (`stream_guard/dispatcher.py:77-92,163-189,233-245`): stops pulling when `len(self._buffer) >= self._spec_limit` or `self._buffer_bytes >= self._max_buffer_bytes` (with documented 1-token byte overshoot at `stream_guard/dispatcher.py:51-54`) and waits for consumer ACKs when `_unread_committed >= _max_inflight` (`stream_guard/dispatcher.py:173-181`).
  * Measured (`benchmarks/bench_core.py:394-490`, `benchmarks/result_core_buffer.json`): with `speculative_buffer_limit=8`, `max_inflight_commits=16`, 100-B tokens, peak speculative buffer stayed at **8** tokens (800 B) against a limit of **8** tokens (`0/60` samples over limit; total in-memory tokens peaked at 32 across `_buffer`, `_producer_event_q`, and `_committed_q`). Also asserted in `tests/test_bounded_backpressure.py:31-140` and `tests/test_slow_consumer_cancellation.py:31-143` (peak 1 vs limit 1).

### Bullet 4
> Verified with `55` pytest-asyncio tests (`89`% coverage) including 50 concurrent streams with randomized cancellation asserting per-stream accounting invariants and zero leaked streams; served 200 concurrent synthetic streams at ~16k tokens/s. Exposed HTTP-streaming, WebSocket and Prometheus metrics endpoints with an Ollama adapter; Dockerized.

* **Verdict (with `[N] = 55`, `[Z] = 89`):** **PARTIALLY TRUE** — tests, coverage (89% combined: 88% `stream_guard/`, 93% `example/`), 50-stream randomized cancellation, endpoints, Ollama adapter, and Docker are all **TRUE**, while `~16k tokens/s` is **OUTDATED** (current measured 200-stream throughput is **~79k tokens/s**, median **78,901.5 tokens/s**).
* **Evidence:**
  * 55 passing tests / 89% combined coverage: `python -m coverage run --branch --source=stream_guard,example -m pytest -q -rA` (`tests/` 17 test files).
  * 50 concurrent streams with randomized cancellation: `tests/test_concurrent_cancellation.py:34-161` asserts all 50/50 streams aborted with `client_disconnected`, `produced >= committed >= consumed`, `all(p.halted)`, all session tasks `.done()`, and `active_streams._value.get() == 0`.
  * 200 concurrent synthetic streams: `benchmarks/bench_core.py:505-593`, `benchmarks/result_core_concurrency_200_run{1,2,3}.json` measured **73,296.3 / 84,139.0 / 78,901.5 tokens/s** (median **78,901.5 tokens/s**), 200/200 completed, 0 leaked streams, 0 pending tasks.
  * Endpoints & Ollama adapter: `example/app.py:21-38` (`/metrics`, `/metrics.json`), `example/app.py:45-123` (`/stream`), `example/app.py:130-212` (`/ws`), `example/ollama_provider.py:8-60` (`OllamaProducer`), tested in `tests/test_app_endpoints.py:109-266` and `tests/test_ollama_provider.py:47-185`, plus real Ollama `qwen2.5:3b` benchmark (`benchmarks/result_ollama.json`).
  * Dockerized: `docker/Dockerfile:1-19`, `docker/docker-compose.yml:1-11`; built `streamguard:test`, ran container, and verified `/metrics` and `/metrics.json` returned HTTP 200.

---

## 4. Updated Resume-Ready Bullets

* Built a self-hosted Python `asyncio` LLM streaming control layer (`StreamSession`, `ProducerAdapter`, `Dispatcher`, `ChunkWriter`) where client disconnect cancels and awaits the producer task, halting controlled 10 ms-cadence generation in **0.76 ms p50 / 1.57 ms p95 / 1.93 ms p99** across 250 HTTP disconnect trials (0 failures) and halting 200/200 non-cooperative producers with 0 post-cancel tokens.
* Cut wasted token spend on aborted streams and fixed per-stream receipt accounting (`produced >= committed >= consumed` plus `estimated_prevented` / `prevented_lower_bound`): in a synthetic 200-token benchmark, aborting after 20/50/100/150 tokens prevented **88% / 72% / 48% / 24%** of generation.
* Enforced bounded buffering with explicit backpressure across the event queue, speculative buffer, and downstream `ChunkWriter`: under a slow consumer (0 ms producer vs 20 ms/read), peak speculative buffer stayed at **8 tokens** against a limit of **8** (0/60 samples over limit).
* Verified with **55** pytest tests (**89%** combined statement+branch coverage across `stream_guard` and `example`), including 50 concurrent streams with randomized cancellation asserting per-stream accounting invariants and zero leaked streams; served 200 concurrent synthetic streams at **~79k tokens/s** (median 78,901.5 tok/s). Exposed FastAPI `/stream`, `/ws`, `/metrics`, and `/metrics.json` endpoints with an Ollama adapter (`qwen2.5:3b`); packaged and verified in Docker.
