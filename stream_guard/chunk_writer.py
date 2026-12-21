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

    async def write_committed(self, chunks: list[str]) -> None:
        """
        Write a batch of committed chunks downstream.

        Blocks (backpressure) when the downstream bounded queue is full.
        """
        for chunk in chunks:
            if self._write_delay:
                await asyncio.sleep(self._write_delay)

            await self._committed_q.put(chunk)

    async def write_eos(self) -> None:
        """
        Write EOS downstream exactly once.
        """
        if self._eos_written:
            raise RuntimeError("EOS already written")

        await self._committed_q.put(EOS)
        self._eos_written = True
