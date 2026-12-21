import asyncio

import pytest

from stream_guard.chunk_writer import ChunkWriter
from stream_guard.observability.metrics import active_streams, streams_aborted
from stream_guard.receipt import CancelCategory
from stream_guard.session import StreamSession


class WaitingProducer:
    async def run(self, *, out, cancel_event):
        await out("first")
        await cancel_event.wait()


def _aborted_user_count() -> float:
    return streams_aborted.labels(category=CancelCategory.USER.value)._value.get()


def _aborted_system_count() -> float:
    return streams_aborted.labels(category=CancelCategory.SYSTEM.value)._value.get()


@pytest.mark.asyncio
async def test_double_cancel_updates_metrics_once():
    gauge_before = active_streams._value.get()
    aborted_before = _aborted_user_count()

    session = StreamSession(
        producer=WaitingProducer(),
        writer=ChunkWriter(asyncio.Queue()),
        speculative_buffer_limit=2,
        max_inflight_commits=2,
        timeout_seconds=None,
    )
    session.start()
    assert active_streams._value.get() == gauge_before + 1

    session.cancel(reason="client_disconnected", category=CancelCategory.USER)
    session.cancel(reason="client_disconnected", category=CancelCategory.USER)

    assert active_streams._value.get() == gauge_before
    assert _aborted_user_count() == aborted_before + 1

    receipt = await asyncio.wait_for(session.shutdown(), timeout=2.0)
    assert receipt.cancel_reason == "client_disconnected"
    assert active_streams._value.get() == gauge_before
    assert _aborted_user_count() == aborted_before + 1

    # shutdown() after an abort must not double count or underflow either
    again = await session.shutdown()
    assert again is receipt
    assert active_streams._value.get() == gauge_before
    assert _aborted_user_count() == aborted_before + 1


@pytest.mark.asyncio
async def test_cancel_after_completion_does_not_touch_metrics():
    gauge_before = active_streams._value.get()
    user_before = _aborted_user_count()
    system_before = _aborted_system_count()

    class OneTokenProducer:
        async def run(self, *, out, cancel_event):
            await out("only")

    session = StreamSession(
        producer=OneTokenProducer(),
        writer=ChunkWriter(asyncio.Queue()),
        speculative_buffer_limit=1,
        max_inflight_commits=1,
        timeout_seconds=None,
    )
    session.start()
    handle = session.handle
    tokens = []
    while True:
        token = await asyncio.wait_for(handle.read(), timeout=1.0)
        if token is None:
            break
        tokens.append(token)
    receipt = await asyncio.wait_for(session.shutdown(), timeout=1.0)
    assert receipt.cancel_reason == "completed"
    assert tokens == ["only"]

    session.cancel(reason="late_cancel", category=CancelCategory.USER)
    session.cancel(reason="late_shutdown", category=CancelCategory.SYSTEM)

    assert active_streams._value.get() == gauge_before
    assert _aborted_user_count() == user_before
    assert _aborted_system_count() == system_before
    assert (await session.shutdown()).cancel_reason == "completed"
