# Architecture

StreamGuard separates upstream production, stream dispatch, downstream commitment, and final accounting.

```text
Producer
  -> ProducerAdapter
  -> bounded speculative event queue
  -> Dispatcher
  -> ChunkWriter / committed queue
  -> StreamHandle consumer

StreamSession coordinates tasks and terminal state.
StreamReceipt snapshots final accounting.
```

## Responsibilities

### Producer and adapter

The producer emits tokens through `out(token)` and observes `cancel_event`. `ProducerAdapter` aligns producer emissions with StreamGuard protocol accounting.

### Dispatcher

The dispatcher moves accepted upstream events toward downstream commitment and applies bounded buffering and backpressure controls.

### Chunk writer

The chunk writer is the downstream committed-token boundary. It is responsible for writing committed chunks and EOS protocol behavior; it does not apply producer policy.

### Session

`StreamSession` owns task startup, cancellation intent, terminal state, shutdown, and receipt creation.

## Cancellation semantics

Cancellation is cooperative with respect to producer code. StreamGuard sets the cancellation event and shutdown also cancels and awaits background tasks. A producer that does not observe cancellation or blocks in non-cancellable work cannot be forcibly stopped from Python without task cancellation cooperation.

## Receipts

Accounting fields are snapshot values. `produced >= committed >= consumed` is the intended invariant. A known `max_tokens` can support an estimated prevented count; without a known cap, prevented generation cannot be known exactly and the receipt exposes a lower-bound field.

## Deployment scope

The core is an in-process, single-process asyncio library. Distributed coordination, durable receipt storage, provider-side cancellation, and cryptographic receipt guarantees are outside this package.
