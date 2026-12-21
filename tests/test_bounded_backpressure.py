import asyncio

import pytest

from stream_guard.chunk_writer import ChunkWriter
from stream_guard.receipt import CancelCategory
from stream_guard.session import StreamSession


class BusyProducer:
    """Emits as fast as the runtime accepts (no sleeps)."""

    def __init__(self, token: str):
        self.token = token
        self.generated = 0
        self.halted = False

    async def run(self, *, out, cancel_event):
        try:
            while not cancel_event.is_set():
                await out(self.token)
                self.generated += 1
        finally:
            self.halted = True


async def _stop(session):
    session.cancel(reason="test_done", category=CancelCategory.USER)
    await asyncio.wait_for(session.shutdown(), timeout=2.0)
    await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_buffer_queue_and_producer_are_bounded_under_backpressure():
    spec_limit = 3
    max_inflight = 3
    producer = BusyProducer("x" * 10)
    session = StreamSession(
        producer=producer,
        writer=ChunkWriter(asyncio.Queue()),
        speculative_buffer_limit=spec_limit,
        max_inflight_commits=max_inflight,
        timeout_seconds=None,
        max_buffer_bytes=10_000,
    )
    assert session._producer_event_q.maxsize == spec_limit
    assert session.handle._committed_q.maxsize == max_inflight

    session.start()
    await asyncio.sleep(0.05)

    dispatcher = session._dispatcher
    # No consumer is reading: the pipeline fills to its configured capacity
    # and then the producer must block instead of generating unbounded tokens.
    assert len(dispatcher._buffer) <= spec_limit
    assert session._producer_event_q.qsize() <= spec_limit
    assert session.handle._committed_q.qsize() <= max_inflight

    generated_first = producer.generated
    await asyncio.sleep(0.05)
    generated_second = producer.generated

    assert not session._producer_task.done(), "blocked producer task should still be pending"
    assert generated_second == generated_first, "producer must stay blocked while buffers are full"
    # At most: event queue (spec_limit) + speculative buffer (spec_limit)
    # + committed/unacked (max_inflight).
    assert generated_second <= spec_limit + spec_limit + max_inflight

    await _stop(session)
    assert producer.halted


@pytest.mark.asyncio
async def test_speculative_buffer_never_exceeds_token_limit():
    spec_limit = 4
    producer = BusyProducer("x" * 16)
    session = StreamSession(
        producer=producer,
        writer=ChunkWriter(asyncio.Queue()),
        speculative_buffer_limit=spec_limit,
        max_inflight_commits=spec_limit,
        timeout_seconds=None,
        max_buffer_bytes=1_000_000,
    )
    session.start()

    peak = 0
    for _ in range(30):
        peak = max(peak, len(session._dispatcher._buffer))
        await asyncio.sleep(0.003)

    assert peak <= spec_limit
    await _stop(session)


@pytest.mark.asyncio
async def test_speculative_buffer_byte_limit_with_documented_one_token_overshoot():
    token_bytes = 100
    spec_limit = 50
    max_buffer_bytes = 350
    producer = BusyProducer("x" * token_bytes)
    writer = ChunkWriter(asyncio.Queue())
    session = StreamSession(
        producer=producer,
        writer=writer,
        speculative_buffer_limit=spec_limit,
        max_inflight_commits=8,
        timeout_seconds=None,
        max_buffer_bytes=max_buffer_bytes,
    )
    session.start()

    peak_bytes = 0
    for _ in range(40):
        peak_bytes = max(peak_bytes, session._dispatcher._buffer_bytes)
        await asyncio.sleep(0.002)

    # The byte limit is checked before pulling the next event; one token may
    # overshoot it by at most that token's UTF-8 payload size.
    assert peak_bytes <= max_buffer_bytes + token_bytes
    assert peak_bytes >= max_buffer_bytes
    await _stop(session)


@pytest.mark.asyncio
async def test_chunk_writer_blocks_when_downstream_queue_is_full():
    writer = ChunkWriter(max_queue_size=1)
    assert writer.committed_q.maxsize == 1

    task = asyncio.create_task(writer.write_committed(["a", "b", "c"]))
    await asyncio.sleep(0.02)
    assert not task.done(), "writer must block on a full downstream queue"

    assert await writer.committed_q.get() == "a"
    await asyncio.sleep(0.02)
    assert not task.done(), "writer must still block while queue is full"

    assert await writer.committed_q.get() == "b"
    await asyncio.wait_for(task, timeout=1.0)
    assert await writer.committed_q.get() == "c"
