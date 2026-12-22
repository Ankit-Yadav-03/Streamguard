# API reference

This reference describes the public classes used by the core package. Method and constructor signatures are the source of truth.

## `StreamSession`

```python
StreamSession(
    *,
    producer,
    writer,
    speculative_buffer_limit,
    max_inflight_commits,
    timeout_seconds=None,
    max_buffer_bytes=1_000_000,
    max_tokens=None,
)
```

- `producer`: object implementing `async def run(*, out, cancel_event)`.
- `writer`: `ChunkWriter` used for downstream committed tokens.
- `speculative_buffer_limit`: maximum size of the producer-event queue.
- `max_inflight_commits`: maximum downstream in-flight commits.
- `timeout_seconds`: optional session timeout.
- `max_buffer_bytes`: maximum configured buffer byte bound.
- `max_tokens`: optional known generation cap used for prevented-token estimates.

Methods:

- `start()`: start producer and dispatcher tasks.
- `cancel(*, reason, category)`: request cancellation.
- `shutdown()`: await terminal tasks and return a `StreamReceipt`.

The session exposes `session.handle`, a `StreamHandle`.

## `StreamHandle`

- `async read() -> str | None`: read the next downstream token or terminal value. Cancellation behavior is implemented through the stream protocol and may raise `asyncio.CancelledError`.
- `signal_disconnect()`: signal a client disconnect and request stream cancellation.

## `ChunkWriter`

```python
ChunkWriter(
    committed_q=None,
    *,
    max_queue_size=16,
    write_delay=0.0,
)
```

The writer accepts committed chunks and exposes downstream committed queue behavior.

## `StreamReceipt`

`StreamReceipt` is a frozen dataclass containing:

- Stream identity and cancellation reason/category.
- Lifecycle timestamps.
- `produced`, `committed`, and `consumed` counts.
- Optional `max_tokens` and `produced_at_abort`.
- `estimated_prevented` when a generation cap is known.
- `prevented_lower_bound` when no generation cap is known.

Receipts do not provide cryptographic immutability or durable storage.

## `CancelCategory`

`CancelCategory` has `USER`, `POLICY`, and `SYSTEM` values.
