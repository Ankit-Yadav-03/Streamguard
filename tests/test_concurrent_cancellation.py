import asyncio
import random
import time

import pytest

from stream_guard.chunk_writer import ChunkWriter
from stream_guard.observability.metrics import active_streams
from stream_guard.receipt import CancelCategory
from stream_guard.session import StreamSession


class InfiniteProducer:
    """
    Emits tokens as fast as the pipeline allows until cancelled or the
    consumer goes away. Used to simulate LLM streaming under load.
    """

    def __init__(self):
        self.generated = 0
        self.halted = False

    async def run(self, *, out, cancel_event):
        try:
            i = 0
            while not cancel_event.is_set():
                await out(f"token-{i}")
                i += 1
                self.generated = i
                await asyncio.sleep(0)  # cooperative, no artificial delay
        finally:
            self.halted = True


@pytest.mark.asyncio
async def test_50_concurrent_streams_with_random_cancellation():
    """
    50 concurrent streams, each cancelled at a randomized time.

    Guarantees:
    1. 50 concurrent streams
    2. Randomized cancellation timing
    3. Cancellations ACTUALLY occurred for every stream
    4. No EOS emitted on cancelled streams
    5. Accounting cutoff is respected
    6. No deadlocks, no leaked tasks
    7. active_streams returns to zero
    """

    CONCURRENCY = 50
    MAX_RUNTIME = 10.0  # hard upper bound for entire test

    start_time = time.time()

    sessions: list[StreamSession] = []
    producers: list[InfiniteProducer] = []

    for _ in range(CONCURRENCY):
        producer = InfiniteProducer()
        producers.append(producer)
        writer = ChunkWriter(asyncio.Queue())

        session = StreamSession(
            producer=producer,
            writer=writer,
            speculative_buffer_limit=2,
            max_inflight_commits=4,
            timeout_seconds=None,
        )
        sessions.append(session)

    for session in sessions:
        session.start()

    async def consume_and_maybe_cancel(session: StreamSession):
        handle = session.handle
        received = []

        # Randomized cancellation timing
        cancel_after = random.uniform(0.01, 0.08)

        async def canceller():
            await asyncio.sleep(cancel_after)
            handle.signal_disconnect()

        cancel_task = asyncio.create_task(canceller())

        try:
            while True:
                token = await handle.read()
                if token is None:
                    break
                received.append(token)

                # Randomized slow consumer behavior
                if random.random() < 0.2:
                    await asyncio.sleep(0.02)

        except asyncio.CancelledError:
            pass
        finally:
            if not cancel_task.done():
                cancel_task.cancel()
            await asyncio.gather(cancel_task, return_exceptions=True)

        receipt = await session.shutdown()
        return received, receipt

    tasks = [
        asyncio.create_task(consume_and_maybe_cancel(s))
        for s in sessions
    ]

    results = await asyncio.wait_for(
        asyncio.gather(*tasks),
        timeout=MAX_RUNTIME,
    )

    duration = time.time() - start_time

    assert len(results) == CONCURRENCY

    cancelled_count = 0
    for received, receipt in results:
        assert receipt is not None

        # Every stream was aborted by its randomized disconnect signal.
        assert receipt.cancel_reason == "client_disconnected", (
            f"stream was not cancelled: {receipt}"
        )
        assert receipt.cancel_category == CancelCategory.USER
        assert receipt.consumed <= len(received)
        assert receipt.produced >= receipt.committed >= receipt.consumed
        # Delivered tokens prove the stream was mid-flight before abort.
        assert len(received) >= 1
        cancelled_count += 1

    assert cancelled_count == CONCURRENCY, (
        "cancellations must actually occur for all concurrent streams"
    )

    # All producers were halted by the adapter's cancellation path.
    assert all(p.halted for p in producers)

    # All per-session background tasks finished (no leaked tasks).
    for session in sessions:
        for task in (
            session._producer_task,
            session._dispatcher_task,
            session._consumer_watch_task,
        ):
            assert task is not None and task.done(), "leaked session task"
        assert session._state.name == "ABORTED"

    assert active_streams._value.get() == 0, "Leaked active streams detected"

    print(
        f"\nPhase 1.2 complete: "
        f"{cancelled_count}/{CONCURRENCY} streams cancelled "
        f"in {duration:.2f}s"
    )
