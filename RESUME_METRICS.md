# StreamGuard — Measured Metrics, Claim Audit, and Resume Bullet Verdicts

**Measured:** 2026-12-21 · **Python:** 3.14.0 · **OS:** Windows 11 (10.0.26300) · **CPU:** Intel i7-13650HX, 14 cores / 20 logical · **RAM:** 15.71 GB · **GPU:** NVIDIA RTX 3050 6 GB + Intel UHD · **Ollama:** 0.40.19 (`qwen2.5:3b`, 100% GPU)
**Git commit:** NOT MEASURABLE — not a git repository (`git rev-parse HEAD` → `fatal: not a git repository`).
**Labels:** `MEASURED` = executed against this code; `COUNTED` = static count; `SIMULATED` = no headline value uses it. Synthetic/controlled producers are noted in Caveats. Raw outputs: `benchmarks/result_*.json`; scripts: `benchmarks/bench_{core,http_disconnect,ollama}.py`.

## 1. Master metrics table

| Metric | Value | Label | Command / File:Line | Caveats |
|---|---|---|---|---|
| Pytest | **21 passed, 0 failed, 0 skipped, 0 xfailed; 2.65 s** | MEASURED | `python -m pytest -q -rA` | No skip/xfail markers in repo. |
| Coverage, full `stream_guard/` | **74.38% combined**; 76.83% stmts (325/423), 64.00% branches (64/100) | MEASURED | `coverage run --branch --source=stream_guard,example -m pytest`; `coverage report` | Imported-modules-only 88% omits 4 files; do not cite. |
| Coverage, `example/` | **0%** (0/144 stmts, 0/24 branches); src+example 56.30% | MEASURED | same | `/stream`, `/ws`, Ollama adapter, receipts, logging, tracing untested. |
| Cancel, e2e HTTP disconnect | n=250, 0 failures: **p50 2.35 ms, p95 4.84 ms, p99 6.29 ms**; mean 2.56, max 11.52; halted at 8 tokens every trial | MEASURED | `python benchmarks/bench_http_disconnect.py --trials 250 --port 8765`; `example/app.py:86-92` | Real app/uvicorn/aiohttp; controlled 10 ms producer substituted for Ollama; receipt sink redirected to temp. |
| Cancel, core, 10 ms cadence | n=500 run2: **p50 7.21 ms, p95 22.73 ms, p99 24.95 ms**; mean 8.16, max 25.28 | MEASURED | `python benchmarks/bench_core.py latency`; `result_core_latency_run2.json` | Cooperative producer; run1 p50 0.35 / p95 19.32 / p99 23.81 ms (Windows timer jitter). |
| Cancel, core, 100 ms cadence | n=200: **p50 47.20 ms, p95 107.29 ms, p99 113.80 ms** | MEASURED | same | Bounded by producer token cadence. |
| Cancel, non-cooperative producer | **0/200 halted within 20 ms**; mean **1,298.09 tokens** generated post-cancel (794–3,356) | MEASURED | same, `non_cooperative_ignore_cancel` | Adapter suppresses emissions only; forced `shutdown()` cancel p50 20.29 ms. |
| Cancel, real Ollama (supplementary) | n=30: p50 **14.14 ms**, p95 14.58 ms, p99 14.78 ms | MEASURED | `python benchmarks/bench_ollama.py --model qwen2.5:3b --trials 10` | Tracks ~14 ms token cadence; n<200. |
| Tokens prevented, fast consumer (200-token baseline) | abort after 20/50/100/150 delivered: **176/144/96/48 = 88.0%/72.0%/48.0%/24.0%** | MEASURED | `python benchmarks/bench_core.py tokens`; `result_core_tokens.json` | Synthetic cooperative producer; receipt `estimated_prevented` = **0** in all four; receipt `consumed` 16/48/96/144 vs 20/50/100/150 delivered. |
| Tokens prevented, slow consumer (20 ms/read) | abort after 10/20/50 delivered: **172.33/151.67/91.67 = 86.17%/75.83%/45.83%** | MEASURED | same, `slow_consumer` | Receipt `estimated_prevented` only 3.67/12.33/42.33; producer runs ahead unboundedly. |
| Peak buffer (`speculative_buffer_limit=8`, `max_inflight_commits=16`, 100-B tokens) | `_buffer` **7,345 tokens / 734,500 B = 918.12× limit**; 149/150 samples over limit; peak total 7,362 tokens / 736,200 B | MEASURED | `python benchmarks/bench_core.py buffer`; `dispatcher.py:75,164,167-176` | Earlier repeat 8,165 tokens / 816,500 B. **No configured byte bound**; queues unbounded. |
| Concurrency 50 / 100 / 200 streams × 200 tokens (3 runs each) | median **17,691.6 / 17,679.1 / 16,009.8 tok/s**; elapsed 0.565 / 1.131 / 2.499 s; peak RSS delta **1.01 / 2.29 / 4.52 MB**; 100% completed; gauge 0.0; 0 pending tasks | MEASURED | `python benchmarks/bench_core.py concurrency --streams N --tokens 200` ×3; `result_core_concurrency_*.json` | Synthetic finite producers on one process/event loop. |
| Ollama overhead, TTFT | direct median 45.92 ms; `spec_limit=8` 143.55 ms = **+97.63 ms / +212.61%**; `spec_limit=1` 45.75 ms = **−0.17 ms / −0.36%** | MEASURED | `python benchmarks/bench_ollama.py --model qwen2.5:3b --trials 10`; `result_ollama.json` | 10 trials, alternating order, same prompt. Batch 8 adds ~7 token intervals to TTFT. |
| Ollama overhead, per-token | mean gap direct 14.048 ms; spec8 12.556 ms (artifact: p50 gap 0.0014 ms, p95 112.46 ms per 8-token batch ≈ 14.06 ms/token); spec1 14.051 ms = **+0.0024 ms / +0.02%** | MEASURED | same | Negative mean for spec8 is batching artifact, **not** a speedup; token counts varied. |
| LOC | `stream_guard/` **1,047 physical / 798 non-blank** (14 files); `tests/` 1,264 / 989 (11); `example/` 287 / 232 (3) | COUNTED | recursive `.py` count excluding `__pycache__` | — |
| Endpoints | **4 app endpoints** (`/metrics`, `/metrics.json`, `/stream`, `/ws`) out of 8 FastAPI routes | COUNTED | `example/app.py:25-27,30-42,49,134` | `/metrics` 200 (2,101 B), `/metrics.json` 200 (2,195 B) manual; `/stream` & `/ws` never run by pytest. |
| Double-cancel integrity | `active_streams` = **−1.0**; aborted counter = **2.0** after two cancels | MEASURED | isolated demo; `session.py:149-153` | Metrics updated before RUNNING-state guard. |
| `signal_disconnect()` only | session stays `RUNNING`; gauge stays 1.0; blocked `handle.read()` unfinished after 300 ms | MEASURED | isolated demo; `handle.py:92-98,129-137` | Only sets `cancel_event`; no abort/finalize or read wakeup. |

## 2. Resume bullet audit (pasted bullets)

| # | Bullet (condensed) | Verdict | What to cut / qualify |
|---|---|---|---|
| 1 | Self-hosted control plane; disconnect propagates cancellation, halts generation, stops spend, keeps buffer growth bounded | **PARTIALLY TRUE** | **"Keeps buffer growth bounded" is FALSE** (918× over 8-token limit; unbounded queues; no byte cap). Cancellation is cooperative: non-cooperative 0/200 halted; blocked read stalled >300 ms; token prevention 88/72/48/24% synthetic. |
| 2 | Enforced bounded buffering with explicit backpressure and invariants (produced 2 committed 2 consumed); receipts with timestamps, counts, prevented-token estimates | **PARTIALLY TRUE** | **Bounded buffering/backpressure is FALSE** — cut it. `produced >= committed >= consumed` TRUE for dispatcher-processed events (ordering, not equality). Receipts in-memory; JSONL only in untested example app; `estimated_prevented` reported 0 vs 176 actually prevented; `consumed` lags delivery. |
| 3 | Verified with 21 pytest-asyncio tests incl. 50 simultaneous streams with randomized cancellation asserting per-receipt invariants and zero leaks | **PARTIALLY TRUE** | 21 passed/0 skipped in 2.65 s TRUE; 50-stream test asserts `produced >= committed >= consumed` and gauge 0 TRUE. But it never asserts cancellation occurred; "slow consumer" test has no buffer/bound assertion; "abort during finalisation" is timing-dependent; core coverage 74.38%, example 0%. |
| 4 | HTTP-streaming + WebSocket endpoints, Ollama streaming provider integration; Dockerized | **PARTIALLY TRUE** | Endpoints and `OllamaProducer` exist; real Ollama worked 10/10 manual trials. `/stream`, `/ws` never run by pytest; example 0% coverage; default model `"llama3"` not installed. **Docker UNVERIFIED:** Dockerfile + compose exist, but daemon unreachable (CLI 29.8.1; `npipe` connect failed), so image never built/run. |

**Accurate resume-ready bullets (use these):**

1. **Stream control layer:** Built a self-hosted Python asyncio control layer between an LLM producer and client (library + FastAPI example) with cooperative cancellation on client disconnect: HTTP disconnect path p50 2.3 ms / p95 4.8 ms / p99 6.3 ms across 250 controlled-producer trials, preventing 88%/72%/48%/24% of a synthetic 200-token stream when aborted after 20/50/100/150 tokens. Cancellation depends on producer cooperation and token cadence; non-cooperative producers continue generating, and the speculative buffer is currently unbounded.
2. **Accounting and receipts:** Implemented per-stream accounting and in-memory lifecycle receipts (timestamps, token counts, cancel reason/category) with the dispatcher invariant `produced >= committed >= consumed`, asserted across unit, end-to-end, and 50-concurrent-stream tests; the example app appends receipts to JSONL. Buffering is unbounded with no backpressure, and receipt `estimated_prevented` under-reports actual prevented tokens.
3. **Test verification:** Verified with 21 passing pytest-asyncio tests (0 skipped; 2.65 s) covering cooperative cancellation, slow-consumer and misbehaving-producer paths, finalisation-time shutdown, EOS protocol semantics, and 50 concurrent streams with randomized cancellation asserting per-receipt accounting invariants and zero leaked active streams; core `stream_guard` coverage 74.4% combined (example/Ollama adapter 0% automated coverage).
4. **API and integration:** Exposed FastAPI HTTP streaming (`/stream`), WebSocket (`/ws`), and Prometheus metrics endpoints (`/metrics`, `/metrics.json`) with an Ollama streaming adapter (`example/ollama_provider.py`), manually benchmarked against local `qwen2.5:3b` (10/10 trials; overhead vs direct: +97.6 ms TTFT / +212.6% at batch size 8, −0.17 ms TTFT at batch size 1); included Dockerfile/docker-compose configuration (not yet built or run).

**Minimum edits to your originals:** (1) delete "and keeping buffer growth bounded", say "cooperatively halts generation at token cadence"; (2) delete "Enforced bounded buffering with explicit backpressure and", say receipts are in-memory with example JSONL persistence; (3) avoid implying the slow-consumer test verifies backpressure or that cancellation counts are asserted; (4) change "Dockerized" to "includes Dockerfile and docker-compose configuration" unless you build and run it.

## 3. Claim audit (README / QUICKSTART / PRICING)

| Claim | Verdict | Evidence |
|---|---|---|
| Fast cooperative cancellation (`README.md:33`) | **PARTIALLY TRUE** | `session.cancel`→`_abort` sets `_cancel_event` (`session.py:148-165`); checked in `out`/`guarded_emit` (`producer.py:74-84`). Latency = token cadence; non-cooperative 0/200 halted; blocked `read()` stalls (`handle.py:92-98,129-137`). |
| Bounded in-memory buffering and explicit backpressure (`README.md:34`; `PRICING.md:9`) | **FALSE** | Unbounded queues/lists (`session.py:55-57`, `dispatcher.py:75,164`, `chunk_writer.py:38`); no blocking/backpressure; measured 734,500 B peak vs 8-token limit. |
| Hard cancellation cutoff, no producer cooperation (`producer.py:61-65`; `tests/test_cancellation.py:70-75`) | **FALSE** | `ProducerAdapter.run` awaits producer to completion (`producer.py:87-90`); tests manually call `task.cancel()` (`test_cancellation.py:99,195`) masking non-termination; 0/200 non-cooperative halted. |
| Deterministic cancellation on client disconnect (`PRICING.md:7`) | **PARTIALLY TRUE** | Cooperative HTTP path p99 6.29 ms (controlled producer); real Ollama n=30 p95 14.58 ms; non-cooperative/blocked-read cases stall. |
| Accounting invariants `produced >= committed >= consumed` (`README.md:36`) | **TRUE (dispatcher-internal), caveats** | Enforced `dispatcher.py:185,202-206,278-281`; tested. `produced` excludes `event_q` backlog at abort; receipt `consumed` lags delivery; double-cancel corrupts metrics. |
| Per-stream receipts with timestamps, counts, `estimated_prevented` (`README.md:37,109-116`) | **PARTIALLY TRUE** | Receipt in `session.py:168-193`; `estimated_prevented = max(0, produced−committed)` (`session.py:176-179`): reported 0 vs 176 actual (fast), 3.67/12.33/42.33 vs 172/152/92 (slow). Persistence only example app (`app.py:20,73-81`→`receipt_sink.py:12-25`), 0% coverage, swallows write errors. |
| "Every stream produces an immutable receipt" (`QUICKSTART.md:43`) | **FALSE** | Contradicts `README.md:46`; plain append-only JSONL (`receipt_sink.py:19-21`), no hash/signature/fsync; write errors ignored. |
| Tests cover properties + Ollama integration example (`README.md:39`) | **PARTIALLY TRUE / misleading** | 21 core tests pass; `example/` and `receipt_sink.py`/`logging_setup.py`/`tracing.py`/`cancellable_queue.py` 0%; slow-consumer test (10 tokens, 2 reads) asserts no bound; no test calls Ollama, `/stream`, `/ws`, or `/metrics`. |
| EOS emitted once after drain; never on abort (`README.md:101-105`) | **TRUE for tested dispatcher/handle paths** | `dispatcher.py:146-155,214-219`; tests. Caveat: upstream abort with no further consumer read/cancel leaves session `RUNNING`. |
| FastAPI HTTP + WS + Ollama example included (`README.md:81-87`) | **PARTIALLY TRUE** | Routes exist (`app.py:25-42,49-127,134-210`); Ollama adapter manually works; `QUICKSTART.md:56` names nonexistent `example/ollama_producer.py`; curl omits model while default `"llama3"` (`app.py:53`) is not installed. |
| 50 concurrent streams, no leaks, no HOL blocking (`tests/test_concurrent_streams.py`) | **PARTIALLY TRUE** | 50/100/200 synthetic runs completed, gauge 0.0, 0 pending tasks, 16–18k tok/s; randomized-cancel test accepts USER/SYSTEM without asserting cancellation occurred; no 100/200 tests in repo. |
| Prometheus metrics pipeline (`PRICING.md:32`) | **PARTIALLY TRUE** | Wired `metrics.py:8-37`, `session.py:16-20,88-89,144,149-150`, `dispatcher.py:12-15,188,208`; endpoints return 200; double-cancel corrupts gauge/counter; untested endpoints. |
| OpenTelemetry tracing (implied by `observability/tracing.py`) | **FALSE / dead** | `init_tracing()` installs exporter (`tracing.py:10-15`), but no tracer/span is ever created; `current_stream_span` unused; 0% coverage. Do not claim tracing. |
| "Production control plane / receipt-grade financial artifact" (`README.md:4,118-126`; `PRICING.md:5-10`) | **UNVERIFIABLE** | Only local synthetic benchmarks + one local Ollama model (10 trials); no production, distributed, billing, or HTTP/WS load tests. |
| Ollama integration tested (`README.md:39` implied) | **FALSE** | `example/ollama_provider.py` 0% coverage (38 stmts/10 branches missed); manually benchmarked only. |

## 4. Code, test, and docs audit (condensed)

- **Dead / stub / unused:** `cancellable_queue.py` (never imported), `session.wait_for_terminal` (`session.py:196-199`), `ProducerEventType` enum (`producer.py:29-32`), `SampleProducer` (`producer.py:100-117`), `ChunkWriter.write_delay` branch (unused), `ConsumerConsumed` no-op traffic (`handle.py:122-124`; watcher ignores it `session.py:111-125`), tracing spans (unused). No TODO/FIXME/NotImplementedError in source/tests/example.
- **Disabled:** timeout watchdog never enabled — every caller passes `timeout_seconds=None` (`app.py:65,155`; all tests); `_timeout_watchdog` `session.py:128-136` uncovered.
- **Bugs:** unbounded buffer/queues; `_finalize` commits all remainder ignoring `max_inflight` (`dispatcher.py:146-148`); producer not preempted; blocked `handle.read()`/`event_q.get()` not cancellation-aware; `signal_disconnect()` alone leaves session RUNNING/gauge 1.0; double-cancel decrements gauge/increments aborted counter before state guard (`session.py:149-153`); receipt lag/under-report; `_validate_transition` excludes `COMPLETING→ABORTED` (`dispatcher.py:262,271`; static reading); `shutdown()` cancels tasks without awaiting (`session.py:219-226`); `receipt_sink` fails on bare filename (`receipt_sink.py:10`).
- **Weak / misleading tests:** `test_cancellation.py` uses mock emitter and manually `task.cancel()`s; `test_slow_consumer_cancellation.py` checks only receipt category/invariants with 10 tokens; `test_abort_during_finalisation.py` just reads one token then `shutdown()` (timing-dependent); `test_concurrent_cancellation.py` never asserts a cancellation happened; `test_eos_protocol.py` includes tautologies and a local `FakeEOS` test; `test_misbehaving_producer.py` asserts trivial `estimated_prevented >= 0`.
- **Docs discrepancies:** README backpressure claim false; QUICKSTART immutable-receipt claim false; QUICKSTART wrong file `example/ollama_producer.py`; curl omits `model` while default `llama3` not installed; README claims Ollama/tests coverage that is 0%; an 88% coverage figure only counts imported modules.
- **Docker:** `docker/Dockerfile` (`python:3.11-slim`, `pip install -e .`, `uvicorn example.app:app`) and `docker/docker-compose.yml` exist; never built/run (daemon unreachable). Runtime tests used Python 3.14.0 on Windows, not the image's Python 3.11.

## 5. Reproduction

```powershell
python -m pytest -q -rA
python -m coverage run --branch --source=stream_guard,example -m pytest -q; python -m coverage report -m
python benchmarks/bench_core.py latency   # also: tokens, buffer (run separately)
python benchmarks/bench_core.py concurrency --streams 50 --tokens 200    # repeat for 100, 200 (3 runs each)
python benchmarks/bench_ollama.py --model qwen2.5:3b --trials 10
python benchmarks/bench_http_disconnect.py --trials 250 --port 8765
git rev-parse HEAD          # fatal: not a git repository
docker --version; docker info   # CLI 29.8.1 present; daemon unreachable
```

**Artifacts:** `benchmarks/result_{core_latency,core_latency_run2,core_tokens,core_buffer,ollama,http_disconnect}.json` and `benchmarks/result_core_concurrency_{50,100,200}_run{1,2,3}.json`. `receipts/stream_receipts.jsonl` unchanged (2 lines; HTTP benchmark used a temp sink); `.coverage` removed; no source/test/example files edited.
