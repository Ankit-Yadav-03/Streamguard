import asyncio
from typing import Protocol, Union
from dataclasses import dataclass
from enum import Enum, auto



class ClientProducer(Protocol):
    """
    Client-facing streaming producer contract.

    Clients MUST:
    - emit raw tokens via `out(token: str)`
    - stop promptly when cancel_event is set
    - return normally on clean completion
    - NOT emit EOS
    - NOT do accounting
    """

    async def run(
        self,
        *,
        out,                
        cancel_event: asyncio.Event,
    ) -> None:
        ...


class ProducerEventType(Enum):
    TOKEN = auto()
    DONE = auto()
    ABORTED = auto()


@dataclass(frozen=True)
class ProducerToken():
    value: str


@dataclass(frozen=True)
class ProducerDone:
    pass


@dataclass(frozen=True)
class ProducerAborted:
    reason: str


ProducerEvent = Union[
    ProducerToken,
    ProducerDone,
    ProducerAborted,
]


class ProducerAdapter:
    """
    Wraps a client producer and enforces protocol semantics.

    Guarantees:
    - Hard cancellation cutoff: on cancel_event the producer task is cancelled
      and awaited before run() returns
    - No events after cancel
    - DONE only if not cancelled and producer returned normally
    - ABORT only if not cancelled and producer raised
    """

    def __init__(self, producer):
        self._producer = producer
        # Number of tokens the producer has emitted via out() during the run.
        self.emitted_tokens = 0

    async def run(self, *, emit, cancel_event):
        cancelled = False
        self.emitted_tokens = 0

        async def guarded_emit(event: ProducerEvent):
            nonlocal cancelled
            if cancel_event.is_set():
                cancelled = True
                return
            await emit(event)

        async def out(token: str):
            if cancel_event.is_set():
                return
            self.emitted_tokens += 1
            await guarded_emit(ProducerToken(token))

        producer_task = asyncio.create_task(
            self._producer.run(out=out, cancel_event=cancel_event)
        )
        cancel_wait = asyncio.create_task(cancel_event.wait())

        try:
            await asyncio.wait(
                {producer_task, cancel_wait},
                return_when=asyncio.FIRST_COMPLETED,
            )

            if cancel_event.is_set():
                cancelled = True
                if not producer_task.done():
                    producer_task.cancel()
                await asyncio.gather(producer_task, return_exceptions=True)
                return

            # Producer finished first: propagate its outcome.
            if producer_task.cancelled():
                return

            exc = producer_task.exception()
            if exc is not None:
                if not cancel_event.is_set() and not cancelled:
                    await guarded_emit(ProducerAborted(reason=str(exc)))
                return

            if not cancel_event.is_set() and not cancelled:
                await guarded_emit(ProducerDone())

        except asyncio.CancelledError:
            # The adapter itself was cancelled: do not leave the producer
            # running in the background.
            cancelled = True
            if not producer_task.done():
                producer_task.cancel()
            await asyncio.gather(producer_task, return_exceptions=True)
            raise

        finally:
            if not cancel_wait.done():
                cancel_wait.cancel()
            try:
                await cancel_wait
            except (asyncio.CancelledError, Exception):
                pass
            if not producer_task.done():
                producer_task.cancel()
                await asyncio.gather(producer_task, return_exceptions=True)


class SampleProducer:
    """
    Simple demo producer.

    Emits numbered tokens until cancelled.
    """

    async def run(
        self,
        *,
        out,
        cancel_event: asyncio.Event,
    ) -> None:
        i = 0
        while not cancel_event.is_set():
            await out(f"token-{i}")
            i += 1
            await asyncio.sleep(0.01)
