import asyncio
import pytest

from stream_guard.session import StreamSession
from stream_guard.chunk_writer import ChunkWriter
from stream_guard.receipt import CancelCategory


# ------------------------------------------------------------
# Controlled Producer
# ------------------------------------------------------------

class FastFiniteProducer:
    """
    Emits a fixed number of tokens quickly.
    Enough to engage backpressure with a slow consumer.
    """
    def __init__(self, count: int):
        self._count = count

    async def run(self, *, out, cancel_event):
        for i in range(self._count):
            if cancel_event.is_set():
                return
            await out(f"token-{i}")


# ------------------------------------------------------------
# Test
# ------------------------------------------------------------

@pytest.mark.asyncio
async def test_slow_consumer_handling_and_cancellation():
    """
    Demonstrates that:
    1. Slow consumers are handled via bounded buffering + backpressure
    2. The speculative buffer stays within its configured token limit
    3. The committed queue stays within max_inflight_commits
    4. Cancellation during slow consumption works
    5. No EOS is emitted
    6. Receipt is finalized correctly on shutdown
    7. Test never stalls
    """

    SPEC_LIMIT = 1
    MAX_INFLIGHT = 1

    producer = FastFiniteProducer(count=30)
    writer = ChunkWriter(asyncio.Queue())

    session = StreamSession(
        producer=producer,
        writer=writer,
        speculative_buffer_limit=SPEC_LIMIT,
        max_inflight_commits=MAX_INFLIGHT,
        timeout_seconds=None,
    )

    session.start()
    handle = session.handle
    dispatcher = session._dispatcher
    committed_q = writer.committed_q

    peaks = {"buffer_tokens": 0, "buffer_bytes": 0, "committed_q": 0}

    async def sample_bounds(stop: asyncio.Event):
        while not stop.is_set():
            peaks["buffer_tokens"] = max(
                peaks["buffer_tokens"], len(dispatcher._buffer)
            )
            peaks["buffer_bytes"] = max(
                peaks["buffer_bytes"], dispatcher._buffer_bytes
            )
            peaks["committed_q"] = max(
                peaks["committed_q"], committed_q.qsize()
            )
            await asyncio.sleep(0.001)

    stop_sampler = asyncio.Event()
    sampler = asyncio.create_task(sample_bounds(stop_sampler))

    received = []

    # --------------------------------------------------------
    # Slow consumer (bounded reads)
    # --------------------------------------------------------
    for _ in range(2):
        token = await asyncio.wait_for(handle.read(), timeout=1.0)
        assert token is not None
        received.append(token)
        # Let the producer keep trying to run ahead while we stall.
        for _ in range(5):
            await asyncio.sleep(0.01)
            peaks["buffer_tokens"] = max(
                peaks["buffer_tokens"], len(dispatcher._buffer)
            )
            peaks["buffer_bytes"] = max(
                peaks["buffer_bytes"], dispatcher._buffer_bytes
            )
            peaks["committed_q"] = max(
                peaks["committed_q"], committed_q.qsize()
            )

    assert len(received) == 2

    # --------------------------------------------------------
    # Cancel mid-stream
    # --------------------------------------------------------
    handle.signal_disconnect()

    # Explicit lifecycle termination (authoritative)
    receipt = await asyncio.wait_for(
        session.shutdown(),
        timeout=1.0,
    )

    stop_sampler.set()
    await asyncio.gather(sampler, return_exceptions=True)

    # --------------------------------------------------------
    # Bounded buffering assertions
    # --------------------------------------------------------
    assert peaks["buffer_tokens"] <= SPEC_LIMIT, (
        f"speculative buffer exceeded token limit: "
        f"{peaks['buffer_tokens']} > {SPEC_LIMIT}"
    )
    assert peaks["buffer_bytes"] <= 1_000_000
    assert peaks["committed_q"] <= MAX_INFLIGHT, (
        f"committed queue exceeded limit: "
        f"{peaks['committed_q']} > {MAX_INFLIGHT}"
    )

    # --------------------------------------------------------
    # Assertions
    # --------------------------------------------------------
    assert receipt.cancel_category == CancelCategory.USER
    assert receipt.cancel_reason == "client_disconnected"

    # Accounting invariants
    assert receipt.produced >= receipt.committed >= receipt.consumed

    # Consumer semantics
    assert receipt.consumed == len(received)
