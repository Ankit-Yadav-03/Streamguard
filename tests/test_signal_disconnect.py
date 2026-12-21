import asyncio
import time

import pytest

from stream_guard.chunk_writer import ChunkWriter
from stream_guard.observability.metrics import active_streams, streams_aborted
from stream_guard.receipt import CancelCategory
from stream_guard.session import StreamSession, TerminalState


class OneTokenThenWaitProducer:
    def __init__(self):
        self.halted = False
        self.started = asyncio.Event()

    async def run(self, *, out, cancel_event):
        try:
            await out("hello")
            self.started.set()
            await cancel_event.wait()
        finally:
            self.halted = True


def _user_aborts() -> float:
    return streams_aborted.labels(category=CancelCategory.USER.value)._value.get()


@pytest.mark.asyncio
async def test_signal_disconnect_wakes_blocked_read_and_finalizes():
    gauge_before = active_streams._value.get()
    aborts_before = _user_aborts()

    producer = OneTokenThenWaitProducer()
    session = StreamSession(
        producer=producer,
        writer=ChunkWriter(asyncio.Queue()),
        speculative_buffer_limit=1,
        max_inflight_commits=1,
        timeout_seconds=None,
    )
    session.start()
    handle = session.handle

    first = await asyncio.wait_for(handle.read(), timeout=1.0)
    assert first == "hello"

    # Consumer now blocks waiting for a token that will never arrive.
    blocked_read = asyncio.create_task(handle.read())
    await asyncio.sleep(0.02)
    assert not blocked_read.done()

    t0 = time.perf_counter()
    handle.signal_disconnect()

    # The blocked read must wake without anyone else calling read/shutdown.
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(blocked_read, timeout=0.5)
    wake_ms = (time.perf_counter() - t0) * 1000.0
    assert wake_ms < 500.0

    # Disconnect leads to abort + receipt finalization on its own.
    receipt = await asyncio.wait_for(session.wait_for_terminal(), timeout=1.0)
    assert session._state is TerminalState.ABORTED
    assert receipt.cancel_reason == "client_disconnected"
    assert receipt.cancel_category == CancelCategory.USER
    assert receipt.consumed == 1
    assert receipt.produced >= receipt.consumed
    assert active_streams._value.get() == gauge_before
    assert _user_aborts() == aborts_before + 1

    # Producer was cancelled/awaited by the disconnect.
    assert producer.halted is True

    # shutdown() afterwards is idempotent and returns the same receipt.
    assert await asyncio.wait_for(session.shutdown(), timeout=1.0) is receipt
    assert active_streams._value.get() == gauge_before
    assert _user_aborts() == aborts_before + 1


@pytest.mark.asyncio
async def test_signal_disconnect_aborts_when_idle_and_stops_producer():
    gauge_before = active_streams._value.get()

    class HangingProducer:
        def __init__(self):
            self.halted = False

        async def run(self, *, out, cancel_event):
            try:
                await out("chunk")
                await asyncio.sleep(60)
            finally:
                self.halted = True

    producer = HangingProducer()
    session = StreamSession(
        producer=producer,
        writer=ChunkWriter(asyncio.Queue()),
        speculative_buffer_limit=1,
        max_inflight_commits=1,
        timeout_seconds=None,
    )
    session.start()
    assert await asyncio.wait_for(session.handle.read(), timeout=1.0) == "chunk"

    handle = session.handle
    handle.signal_disconnect()
    # A second signal is a no-op.
    handle.signal_disconnect()

    receipt = await asyncio.wait_for(session.wait_for_terminal(), timeout=1.0)
    assert receipt.cancel_reason == "client_disconnected"
    assert producer.halted is True
    assert active_streams._value.get() == gauge_before
