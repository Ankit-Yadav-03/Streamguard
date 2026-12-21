import asyncio

import pytest

from stream_guard.chunk_writer import ChunkWriter
from stream_guard.eos_protocol import EOS


@pytest.mark.asyncio
async def test_write_committed_returns_count_on_fast_path():
    writer = ChunkWriter(max_queue_size=4)
    written = await writer.write_committed(["a", "b", "c"])
    assert written == 3
    assert writer.committed_q.qsize() == 3
    assert [writer.committed_q.get_nowait() for _ in range(3)] == ["a", "b", "c"]


@pytest.mark.asyncio
async def test_write_committed_stops_when_cancelled_while_queue_full():
    cancel_event = asyncio.Event()
    writer = ChunkWriter(max_queue_size=1)
    writer.set_cancel_event(cancel_event)
    assert await writer.write_committed(["first"]) == 1

    task = asyncio.create_task(writer.write_committed(["second", "third"]))
    await asyncio.sleep(0.02)
    assert not task.done(), "writer must block while queue is full"

    cancel_event.set()
    written = await asyncio.wait_for(task, timeout=0.5)
    assert written == 0, "blocked chunk was never queued"
    # Only the originally queued chunk is present.
    assert writer.committed_q.qsize() == 1
    assert writer.committed_q.get_nowait() == "first"


@pytest.mark.asyncio
async def test_write_committed_accounts_partial_batch_before_cancel():
    cancel_event = asyncio.Event()
    writer = ChunkWriter(max_queue_size=2)
    writer.set_cancel_event(cancel_event)

    task = asyncio.create_task(
        writer.write_committed(["a", "b", "c", "d"])
    )
    await asyncio.sleep(0.02)
    assert not task.done()
    # Free one slot so "c" gets queued, then cancel before "d" fits.
    assert writer.committed_q.get_nowait() == "a"
    await asyncio.sleep(0.02)
    cancel_event.set()
    written = await asyncio.wait_for(task, timeout=0.5)
    assert written == 3
    assert [writer.committed_q.get_nowait() for _ in range(2)] == ["b", "c"]


@pytest.mark.asyncio
async def test_cancelled_before_start_writes_nothing():
    cancel_event = asyncio.Event()
    cancel_event.set()
    writer = ChunkWriter(max_queue_size=2)
    writer.set_cancel_event(cancel_event)
    assert await writer.write_committed(["a", "b"]) == 0
    assert writer.committed_q.empty()


@pytest.mark.asyncio
async def test_write_committed_with_delay_stops_after_cancel():
    cancel_event = asyncio.Event()
    writer = ChunkWriter(max_queue_size=4)
    writer.set_cancel_event(cancel_event)
    writer._write_delay = 0.01

    async def cancel_soon():
        await asyncio.sleep(0.015)
        cancel_event.set()

    asyncio.create_task(cancel_soon())
    written = await asyncio.wait_for(
        writer.write_committed(["a", "b", "c", "d"]),
        timeout=1.0,
    )
    assert 0 <= written < 4


@pytest.mark.asyncio
async def test_write_eos_once_and_validation():
    with pytest.raises(ValueError):
        ChunkWriter(max_queue_size=0)
    with pytest.raises(ValueError):
        ChunkWriter().set_max_queue_size(0)

    writer = ChunkWriter(max_queue_size=2)
    await writer.write_eos()
    assert writer.committed_q.get_nowait() is EOS
    with pytest.raises(RuntimeError):
        await writer.write_eos()

    writer2 = ChunkWriter(max_queue_size=2)
    await writer2.write_committed(["x"])
    with pytest.raises(RuntimeError):
        writer2.set_max_queue_size(1)
