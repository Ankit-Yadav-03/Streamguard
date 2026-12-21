import asyncio
from typing import Optional

from stream_guard.eos_protocol import EOS


class ChunkWriter:
    """
    Downstream transport adapter.

    Responsibilities:
    - Write already-committed chunks downstream into a bounded queue
    - Deliver EOS exactly once when instructed
    - Never buffer speculative tokens
    - Never apply policy or accounting
    """

    def __init__(
        self,
        committed_q: Optional[asyncio.Queue[str]] = None,
        *,
        max_queue_size: int = 16,
        write_delay: float = 0.0,
    ):
        if max_queue_size < 1:
            raise ValueError("max_queue_size must be >= 1")
        if committed_q is None:
            committed_q = asyncio.Queue(maxsize=max_queue_size)
        self._committed_q = committed_q
        self._max_queue_size = max_queue_size
        self._write_delay = write_delay
        self._eos_written = False
        self._cancel_event: Optional[asyncio.Event] = None

    @property
    def committed_q(self) -> asyncio.Queue[str]:
        return self._committed_q

    def set_max_queue_size(self, maxsize: int) -> None:
        """Bound the committed queue for a session.

        An unbounded queue (or one with a larger capacity) is replaced with a
        fresh bounded queue. Session construction calls this before exposing
        the handle, so callers must not hold a reference to the old queue.
        """
        if maxsize < 1:
            raise ValueError("maxsize must be >= 1")
        self._max_queue_size = maxsize
        q = self._committed_q
        if q.maxsize == 0 or q.maxsize > maxsize:
            if not q.empty():
                raise RuntimeError(
                    "Cannot rebind a non-empty committed queue"
                )
            self._committed_q = asyncio.Queue(maxsize=maxsize)

    def set_cancel_event(self, cancel_event: Optional[asyncio.Event]) -> None:
        """Attach the session cancellation event.

        When attached, a write that is blocked on a full downstream queue
        stops waiting as soon as the stream is cancelled instead of
        deadlocking until a consumer drains the queue.
        """
        self._cancel_event = cancel_event

    def _is_cancelled(self) -> bool:
        return (
            self._cancel_event is not None
            and self._cancel_event.is_set()
        )

    async def _put_or_cancel(self, chunk) -> bool:
        """Put one chunk into the bounded queue.

        Returns True if the chunk was queued, False if cancellation happened
        while the queue was full (the chunk is not queued in that case).
        """
        if not self._committed_q.full():
            self._committed_q.put_nowait(chunk)
            return True

        cancel_event = self._cancel_event
        if cancel_event is None:
            # No cancellation wiring: plain backpressure wait.
            await self._committed_q.put(chunk)
            return True

        if cancel_event.is_set():
            return False

        put_task = asyncio.create_task(self._committed_q.put(chunk))
        cancel_task = asyncio.create_task(cancel_event.wait())
        try:
            done, _ = await asyncio.wait(
                {put_task, cancel_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if put_task in done and not put_task.cancelled():
                # The chunk was enqueued even if cancellation raced it.
                put_task.result()
                return True
            put_task.cancel()
            await asyncio.gather(put_task, return_exceptions=True)
            return False
        finally:
            if not cancel_task.done():
                cancel_task.cancel()
            await asyncio.gather(cancel_task, return_exceptions=True)

    async def write_committed(self, chunks: list[str]) -> int:
        """
        Write a batch of committed chunks downstream.

        Blocks (backpressure) when the downstream bounded queue is full.
        Returns the number of chunks actually queued (``len(chunks)`` unless
        the stream was cancelled while waiting for queue space).
        """
        written = 0
        for chunk in chunks:
            if self._is_cancelled():
                break
            if self._write_delay:
                await asyncio.sleep(self._write_delay)
                if self._is_cancelled():
                    break

            if await self._put_or_cancel(chunk):
                written += 1
            else:
                break
        return written

    async def write_eos(self) -> None:
        """
        Write EOS downstream exactly once.
        """
        if self._eos_written:
            raise RuntimeError("EOS already written")

        await self._committed_q.put(EOS)
        self._eos_written = True
