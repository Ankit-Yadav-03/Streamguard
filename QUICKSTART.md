# StreamGuard Quickstart
=====================

StreamGuard is a self-hosted streaming control plane that enforces lifecycle termination, cancellation,
backpressure, and per-stream receipt accounting for LLM streams.

## This demo runs a FastAPI streaming server with HTTP + WebSocket endpoints.

### 1. Start the Demo (Docker)

From the repository root:
```
docker compose -f docker/docker-compose.yml up --build
```
This will start StreamGuard on:

* `http://localhost:8000`

### 2. Test HTTP Streaming

Run (requires a running Ollama instance with `qwen2.5:3b` pulled, or pass `&model=<your-model>`):
```bash
curl "http://localhost:8000/stream?prompt=hello&model=qwen2.5:3b"
```
You should see tokens streamed back immediately.

### 3. Test WebSocket Streaming

Install websocat (if needed), then run:
```bash
websocat "ws://localhost:8000/ws?prompt=hello&model=qwen2.5:3b"
```

### 4. Metrics Endpoint

Prometheus metrics are exposed at `/metrics` and `/metrics.json`:
```bash
curl http://localhost:8000/metrics
```

### 5. Receipts

Every stream in the example app appends a JSONL receipt record (best-effort, not cryptographically immutable) to:

* `receipts/stream_receipts.jsonl`
Each receipt includes:
* Tokens produced / committed / consumed
* Termination cause (`completed`, `client_disconnected`, `transport_cancelled`, etc.) and category (`user` / `policy` / `system`)
* Lifecycle timestamps (`started_at`, `cancel_requested_at`, `accounting_cutoff_at`, `finalized_at`)
* Prevented token metrics: `estimated_prevented` (when `max_tokens` is configured) or `prevented_lower_bound` (when `max_tokens` is unknown)

### 6. Integrating Your Own Model Provider

The demo producer lives in:

* `example/ollama_provider.py` (`OllamaProducer`)

To integrate OpenAI / Anthropic / internal LLMs:
* Implement the Producer interface
* Pass it into StreamSession

StreamGuard does not depend on any specific model vendor.
It governs stream lifecycle correctness only.