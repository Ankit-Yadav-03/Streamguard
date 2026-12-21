import asyncio
import time
import pytest

from stream_guard.producer import (
    ProducerAdapter,
    ProducerToken,
    ProducerDone,
    ProducerAborted,
)


# ------------------------------------------------------------
# Test helpers
# ------------------------------------------------------------

class RecordingEmitter:
    """
    Records ProducerEvents emitted by the adapter.
    """
    def __init__(self):
        self.events = []

    async def emit(self, event):
        self.events.append(event)


class MisbehavingProducer:
    """
    Non-cooperative producer: ignores cancel_event and keeps emitting tokens.
    It is stopped only by the adapter cancelling and awaiting its task.
    """
    def __init__(self):
        self.halted = False
        self.loops = 0

    async def run(self, *, out, cancel_event):
        try:
            # Emit one token before cancellation
            await out("before")

            # Keep trying to emit forever, never checking cancel_event
            while True:
                await out("after")
                self.loops += 1
                await asyncio.sleep(0)
        finally:
            self.halted = True


class CleanProducer:
    """
    Producer that emits tokens and returns normally.
    """
    async def run(self, *, out, cancel_event):
        await out("a")
        await out("b")
        return


class ExplodingProducer:
    """
    Producer that raises after emitting a token.
    """
    async def run(self, *, out, cancel_event):
        await out("x")
        raise RuntimeError("boom")


# ------------------------------------------------------------
# Cutoff Tests
# ------------------------------------------------------------

@pytest.mark.asyncio
async def test_cancellation_enforces_ingestion_cutoff():
    """
    Cancellation enforces an ingestion cutoff without external task.cancel().

    Guarantees:
    - Adapter cancels and awaits the producer task
    - Adapter does not emit DONE after cancellation
    - Adapter does not emit ABORTED after cancellation
    - Adapter run() returns on its own
    """
    cancel_event = asyncio.Event()
    emitter = RecordingEmitter()

    producer = MisbehavingProducer()
    adapter = ProducerAdapter(producer)

    task = asyncio.create_task(
        adapter.run(emit=emitter.emit, cancel_event=cancel_event)
    )

    # Allow at least one token to pass
    while not emitter.events:
        await asyncio.sleep(0)

    # Trigger cancellation; the adapter (not the test) must stop the producer
    cancel_event.set()

    await asyncio.wait_for(task, timeout=0.5)

    assert producer.halted, "adapter must await producer cancellation"
    events_at_return = list(emitter.events)
    await asyncio.sleep(0.02)
    assert emitter.events == events_at_return, "no events after cancellation"

    tokens = [e for e in emitter.events if isinstance(e, ProducerToken)]
    dones = [e for e in emitter.events if isinstance(e, ProducerDone)]
    aborts = [e for e in emitter.events if isinstance(e, ProducerAborted)]

    assert tokens
    assert tokens[0].value == "before"
    assert not dones
    assert not aborts


@pytest.mark.asyncio
async def test_done_not_emitted_after_cancellation():
    """
    ProducerDone must not be emitted if cancellation happens first.
    """
    cancel_event = asyncio.Event()
    emitter = RecordingEmitter()

    producer = CleanProducer()
    adapter = ProducerAdapter(producer)

    cancel_event.set()
    await adapter.run(emit=emitter.emit, cancel_event=cancel_event)

    assert not any(isinstance(e, ProducerDone) for e in emitter.events), (
        "ProducerDone must not be emitted after cancellation"
    )


@pytest.mark.asyncio
async def test_aborted_not_emitted_after_cancellation():
    """
    ProducerAborted must not be emitted if cancellation happens first.
    """
    cancel_event = asyncio.Event()
    emitter = RecordingEmitter()

    producer = ExplodingProducer()
    adapter = ProducerAdapter(producer)

    cancel_event.set()
    await adapter.run(emit=emitter.emit, cancel_event=cancel_event)

    assert not any(isinstance(e, ProducerAborted) for e in emitter.events), (
        "ProducerAborted must not be emitted after cancellation"
    )


@pytest.mark.asyncio
async def test_cancellation_is_hard_cutoff_not_best_effort():
    """
    Cancellation is a hard cutoff even for a non-cooperative producer.

    Guarantees:
    - Adapter stops emitting terminal events immediately
    - A producer that ignores cancel_event is cancelled and halts within a
      measured bound without any manual task.cancel() in the test
    """
    cancel_event = asyncio.Event()
    emitter = RecordingEmitter()

    producer = MisbehavingProducer()
    adapter = ProducerAdapter(producer)

    task = asyncio.create_task(
        adapter.run(emit=emitter.emit, cancel_event=cancel_event)
    )

    while not emitter.events:
        await asyncio.sleep(0)

    t0 = time.perf_counter()
    cancel_event.set()
    await asyncio.wait_for(task, timeout=0.5)
    halt_ms = (time.perf_counter() - t0) * 1000.0

    assert producer.halted is True
    assert producer.loops < 10_000, "producer kept looping after cancel"
    # Generous bound to avoid scheduler flakiness; measured typically << 5 ms.
    assert halt_ms < 500.0

    dones = [e for e in emitter.events if isinstance(e, ProducerDone)]
    aborts = [e for e in emitter.events if isinstance(e, ProducerAborted)]

    # HARD invariant: no terminal events after cancellation
    assert not dones
    assert not aborts


@pytest.mark.asyncio
async def test_producer_exception_emits_aborted_without_done():
    emitter = RecordingEmitter()
    producer = ExplodingProducer()
    adapter = ProducerAdapter(producer)

    await adapter.run(emit=emitter.emit, cancel_event=asyncio.Event())

    tokens = [e for e in emitter.events if isinstance(e, ProducerToken)]
    aborts = [e for e in emitter.events if isinstance(e, ProducerAborted)]
    dones = [e for e in emitter.events if isinstance(e, ProducerDone)]
    assert [t.value for t in tokens] == ["x"]
    assert len(aborts) == 1 and "boom" in aborts[0].reason
    assert not dones
    assert adapter.emitted_tokens == 1
