# StreamGuard AsyncIO

[![CI](https://github.com/Ankit-Yadav-03/Streamguard/actions/workflows/ci.yml/badge.svg)](https://github.com/Ankit-Yadav-03/Streamguard/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/streamguard-asyncio.svg)](https://pypi.org/project/streamguard-asyncio/)
[![Python versions](https://img.shields.io/pypi/pyversions/streamguard-asyncio.svg)](https://pypi.org/project/streamguard-asyncio/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

StreamGuard AsyncIO is an asyncio control layer for cancellable token streams. It coordinates producer cancellation, bounded buffering, downstream consumption, completion, and per-stream accounting. It does not generate model tokens and can be used with provider-specific adapters.

This package is an in-process Python library. The included example application demonstrates HTTP, WebSocket, Prometheus, and Ollama integration.

## Installation

Core package:

```powershell
python -m pip install streamguard-asyncio
```

Example application dependencies:

```powershell
python -m pip install "streamguard-asyncio[example]"
```

Python 3.11 or newer is required.

## Quickstart

The following core example starts a session, consumes one token, cancels the stream, and prints its receipt:

```python
import asyncio

from stream_guard.chunk_writer import ChunkWriter
from stream_guard.receipt import CancelCategory
from stream_guard.session import StreamSession


class Producer:
    async def run(self, *, out, cancel_event):
        i = 0
        while not cancel_event.is_set():
            await out(f"token-{i}")
            i += 1
            await asyncio.sleep(0.01)


async def main():
    session = StreamSession(
        producer=Producer(),
        writer=ChunkWriter(asyncio.Queue()),
        speculative_buffer_limit=8,
        max_inflight_commits=8,
    )
    session.start()

    print(await session.handle.read())
    session.cancel(reason="example_cancel", category=CancelCategory.USER)
    receipt = await session.shutdown()
    print(receipt)


asyncio.run(main())
```

## Producer contract

A producer implements:

```python
async def run(self, *, out, cancel_event):
    ...
```

- Emit tokens by awaiting `out(token)`.
- Observe `cancel_event` and return promptly when it is set.
- Do not emit StreamGuard EOS values.
- Do not manage accounting.

StreamGuard treats misbehaving producers separately: cancellation is signaled, and shutdown cancels and awaits background tasks.

## Example application

After installing the `example` extra:

```powershell
python -m uvicorn example.app:app --host 127.0.0.1 --port 18001
```

Useful routes include `/stream`, `/ws`, `/metrics`, and `/metrics.json`. The Ollama adapter expects an Ollama-compatible endpoint when configured.

## API and concepts

See [API reference](docs/API.md) and [architecture](docs/ARCHITECTURE.md).

Main types:

- `StreamSession`: owns stream lifecycle and accounting.
- `StreamHandle`: consumer-facing read/cancel interface.
- `ChunkWriter`: downstream committed-token queue.
- `StreamReceipt`: final immutable accounting snapshot.
- `CancelCategory`: cancellation attribution category.

## Limitations

- Producer cancellation is cooperative unless StreamGuard shutdown cancels/awaits a task.
- Receipts are in-memory. Any persistence in the example is best effort and not cryptographically immutable.
- Sessions are in-process and single-process.
- The library does not guarantee upstream/provider billing behavior.
- Buffering and receipt accounting are not a substitute for provider-side quotas or billing controls.

## Benchmarks

Benchmark figures and methodology are recorded in [RESUME_METRICS.md](RESUME_METRICS.md). Measurements are synthetic unless explicitly identified as an integration measurement. Benchmark caveats include controlled producers, Windows timer jitter, and a single event loop. Ollama measurements require a running Ollama instance.

## Development

```powershell
python -m pip install -e ".[test,example]"
python -m pytest
```

Coverage target:

```powershell
python -m pytest --cov=stream_guard --cov=example --cov-report=term-missing --cov-fail-under=85
```

See [contributing](CONTRIBUTING.md), [security policy](SECURITY.md), and [changelog](CHANGELOG.md).

## License

MIT. See [LICENSE](LICENSE).
