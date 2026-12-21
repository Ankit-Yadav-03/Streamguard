import asyncio
import json

import pytest

from stream_guard.chunk_writer import ChunkWriter
from stream_guard.receipt import CancelCategory
from stream_guard.session import StreamSession


class CountingProducer:
    """Emits tokens up to a fixed count (or forever when count is None)."""

    def __init__(self, count=None):
        self._count = count
        self.generated = 0

    async def run(self, *, out, cancel_event):
        i = 0
        while self._count is None or i < self._count:
            if cancel_event.is_set():
                return
            await out(f"t{i}")
            i += 1
            self.generated = i
            await asyncio.sleep(0)


async def _drain(handle):
    tokens = []
    while True:
        token = await asyncio.wait_for(handle.read(), timeout=2.0)
        if token is None:
            return tokens
        tokens.append(token)


def _make_session(producer, **kwargs):
    return StreamSession(
        producer=producer,
        writer=ChunkWriter(asyncio.Queue()),
        speculative_buffer_limit=2,
        max_inflight_commits=2,
        timeout_seconds=None,
        **kwargs,
    )


@pytest.mark.asyncio
async def test_estimated_prevented_uses_max_tokens_minus_produced_at_abort():
    producer = CountingProducer(count=None)
    session = _make_session(producer, max_tokens=200)
    session.start()

    for _ in range(20):
        assert await asyncio.wait_for(session.handle.read(), timeout=1.0) is not None

    session.cancel(reason="client_disconnected", category=CancelCategory.USER)
    receipt = await asyncio.wait_for(session.wait_for_terminal(), timeout=1.0)

    assert receipt.max_tokens == 200
    # The adapter counts a token handed to out() as produced even if abort
    # happens while that token is waiting for pipeline space, so it is the
    # producer's generated count or one more.
    assert receipt.produced_at_abort in (
        producer.generated,
        producer.generated + 1,
    )
    assert receipt.estimated_prevented == 200 - receipt.produced_at_abort
    assert receipt.estimated_prevented >= 150
    assert receipt.prevented_lower_bound is None


@pytest.mark.asyncio
async def test_estimated_prevented_reports_full_gap_not_just_buffered_tokens():
    """The old formula reported buffered tokens (often 0); with max_tokens the
    receipt reports the full ungenerated budget."""

    class BlockingProducer:
        """Emits 5 tokens then blocks until cancelled (simulating an LLM pause)."""

        async def run(self, *, out, cancel_event):
            for i in range(5):
                await out(f"t{i}")
            await cancel_event.wait()

    session = StreamSession(
        producer=BlockingProducer(),
        writer=ChunkWriter(asyncio.Queue()),
        # spec_limit=1 commits tokens immediately so the consumer can drain
        # all five before the producer blocks on cancel_event.
        speculative_buffer_limit=1,
        max_inflight_commits=1,
        timeout_seconds=None,
        max_tokens=200,
    )
    session.start()
    for _ in range(5):
        assert await asyncio.wait_for(session.handle.read(), timeout=1.0) is not None

    session.cancel(reason="client_disconnected", category=CancelCategory.USER)
    receipt = await asyncio.wait_for(session.wait_for_terminal(), timeout=1.0)

    # Old `produced - committed` would have been 0 here; new formula reports
    # the ungenerated remainder of the 200-token cap.
    assert receipt.produced_at_abort == 5
    assert receipt.estimated_prevented == 195


@pytest.mark.asyncio
async def test_clean_completion_reports_zero_prevented_with_known_max_tokens():
    producer = CountingProducer(count=5)
    session = _make_session(producer, max_tokens=200)
    session.start()

    tokens = await _drain(session.handle)
    receipt = await asyncio.wait_for(session.wait_for_terminal(), timeout=1.0)

    assert len(tokens) == 5
    assert receipt.cancel_reason == "completed"
    assert receipt.estimated_prevented == 0
    assert receipt.prevented_lower_bound is None
    assert receipt.produced_at_abort == 5
    assert receipt.max_tokens == 200


@pytest.mark.asyncio
async def test_unknown_max_tokens_uses_documented_lower_bound_field():
    class OneBufferedThenWaitProducer:
        async def run(self, *, out, cancel_event):
            await out("t0")
            await cancel_event.wait()

    session = _make_session(OneBufferedThenWaitProducer())
    session.start()
    # Let the dispatcher pull the token into the speculative buffer; with
    # spec_limit=2 and no consumer read it is never committed.
    await asyncio.sleep(0.02)
    assert session._dispatcher.get_accounting_snapshot().produced == 1

    session.cancel(reason="client_disconnected", category=CancelCategory.USER)
    receipt = await asyncio.wait_for(session.wait_for_terminal(), timeout=1.0)

    assert receipt.max_tokens is None
    assert receipt.estimated_prevented is None
    assert receipt.produced == 1
    assert receipt.committed == 0
    assert receipt.produced_at_abort == 1
    assert receipt.prevented_lower_bound == max(
        0, receipt.produced - receipt.committed
    )
    assert receipt.prevented_lower_bound == 1


@pytest.mark.asyncio
async def test_clean_completion_without_max_tokens_has_zero_lower_bound():
    producer = CountingProducer(count=3)
    session = _make_session(producer)
    session.start()

    tokens = await _drain(session.handle)
    receipt = await asyncio.wait_for(session.wait_for_terminal(), timeout=1.0)

    assert tokens == ["t0", "t1", "t2"]
    assert receipt.estimated_prevented is None
    assert receipt.prevented_lower_bound == 0


def test_max_tokens_validation_and_receipt_json_serializable():
    with pytest.raises(ValueError):
        _make_session(CountingProducer(count=1), max_tokens=0)
    with pytest.raises(ValueError):
        _make_session(CountingProducer(count=1), max_tokens=-5)

    async def finalize():
        session = _make_session(CountingProducer(count=1), max_tokens=10)
        session.start()
        await _drain(session.handle)
        return await session.wait_for_terminal()

    receipt = asyncio.run(finalize())
    payload = json.loads(json.dumps(receipt.__dict__))
    assert payload["max_tokens"] == 10
    assert payload["produced_at_abort"] == 1
    assert payload["estimated_prevented"] == 0
    assert payload["prevented_lower_bound"] is None
