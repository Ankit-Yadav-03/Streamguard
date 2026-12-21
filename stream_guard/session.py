import asyncio
import time
import uuid
from enum import Enum, auto
from typing import Optional

from stream_guard.chunk_writer import ChunkWriter
from stream_guard.producer import ClientProducer, ProducerAdapter
from stream_guard.dispatcher import Dispatcher
from stream_guard.handle import (
    StreamHandle,
    ConsumerEOSObserved,
    ConsumerCancelled,
)
from stream_guard.receipt import StreamReceipt, CancelCategory
from stream_guard.observability.metrics import (
    streams_aborted,
    streams_started,
    active_streams,
)


class TerminalState(Enum):
    RUNNING = auto()
    COMPLETED = auto()
    ABORTED = auto()


class StreamSession:
    """
    Session rebuilt around terminal protocol states
    with authoritative accounting.
    """

    def __init__(
        self,
        *,
        producer: ClientProducer,
        writer: ChunkWriter,
        speculative_buffer_limit: int,
        max_inflight_commits: int,
        timeout_seconds: Optional[float] = None,
        max_buffer_bytes: int = 1_000_000,
        max_tokens: Optional[int] = None,
    ):
        if speculative_buffer_limit < 1:
            raise ValueError("speculative_buffer_limit must be >= 1")
        if max_inflight_commits < 1:
            raise ValueError("max_inflight_commits must be >= 1")
        if max_buffer_bytes < 1:
            raise ValueError("max_buffer_bytes must be >= 1")
        if max_tokens is not None and max_tokens < 1:
            raise ValueError("max_tokens must be >= 1")

        self.stream_id = uuid.uuid4().hex

        self._state = TerminalState.RUNNING
        self._started_at = time.time()
        self._finalized_at: Optional[float] = None

        self._cancel_event = asyncio.Event()
        self._cancel_reason: Optional[str] = None
        self._cancel_category: Optional[CancelCategory] = None
        self._accounting_cutoff_at: Optional[float] = None

        self._producer_event_q = asyncio.Queue(maxsize=speculative_buffer_limit)
        # ACKs are consumer-side consumption notifications, not work queued
        # for the consumer; they stay unbounded so a cancelled consumer can
        # never block while reporting an already-delivered token. Unacked
        # in-flight tokens are still bounded by max_inflight_commits in the
        # dispatcher and chunk writer.
        self._ack_q = asyncio.Queue()
        self._consumer_event_q = asyncio.Queue()

        writer.set_max_queue_size(max_inflight_commits)
        writer.set_cancel_event(self._cancel_event)

        self._producer_adapter = ProducerAdapter(producer)

        self._dispatcher = Dispatcher(
            event_q=self._producer_event_q,
            writer=writer,
            ack_q=self._ack_q,
            cancel_event=self._cancel_event,
            speculative_buffer_limit=speculative_buffer_limit,
            max_inflight_commits=max_inflight_commits,
            max_buffer_bytes=max_buffer_bytes,
        )

        self.handle = StreamHandle(
            stream_id=self.stream_id,
            committed_q=writer.committed_q,
            ack_q=self._ack_q,
            consumer_event_q=self._consumer_event_q,
            cancel_event=self._cancel_event,
            on_disconnect=self._on_client_disconnect,
        )

        self._producer_task = None
        self._dispatcher_task = None
        self._consumer_watch_task = None
        self._timeout_task = None

        self._terminal_event = asyncio.Event()
        self._finalize_task: Optional[asyncio.Task] = None

        self._timeout_seconds = timeout_seconds
        self._max_tokens = max_tokens
        self._receipt: Optional[StreamReceipt] = None


    def start(self) -> None:
        streams_started.inc()
        active_streams.inc()

        self._producer_task = asyncio.create_task(self._run_producer())
        self._dispatcher_task = asyncio.create_task(self._dispatcher.run())
        self._consumer_watch_task = asyncio.create_task(
            self._watch_consumer_events()
        )

        if self._timeout_seconds is not None:
            self._timeout_task = asyncio.create_task(self._timeout_watchdog())


    async def _run_producer(self) -> None:
        async def emit(event):
            # Bounded queue: this blocks the producer when the pipeline is full.
            await self._producer_event_q.put(event)

        await self._producer_adapter.run(
            emit=emit,
            cancel_event=self._cancel_event,
        )


    def _on_client_disconnect(self) -> None:
        self._abort(
            reason="client_disconnected",
            category=CancelCategory.USER,
        )


    async def _watch_consumer_events(self) -> None:
        while self._state is TerminalState.RUNNING:
            event = await self._consumer_event_q.get()
            self._consumer_event_q.task_done()

            if isinstance(event, ConsumerEOSObserved):
                self._complete()
                return

            if isinstance(event, ConsumerCancelled):
                self._abort(
                    reason=event.reason,
                    category=CancelCategory.USER,
                )
                return


    async def _timeout_watchdog(self) -> None:
        try:
            await asyncio.sleep(self._timeout_seconds)
            self._abort(
                reason="timeout",
                category=CancelCategory.SYSTEM,
            )
        except asyncio.CancelledError:
            return


    def _complete(self) -> None:
        if self._state is not TerminalState.RUNNING:
            return

        self._state = TerminalState.COMPLETED
        active_streams.dec()
        self._terminal_event.set()
        self._ensure_finalize_task()


    def _abort(self, *, reason: str, category: CancelCategory) -> None:
        if self._state is not TerminalState.RUNNING:
            return

        self._state = TerminalState.ABORTED
        streams_aborted.labels(category=category.value).inc()
        active_streams.dec()
        self._cancel_reason = reason
        self._cancel_category = category
        self._accounting_cutoff_at = time.time()
        self._cancel_event.set()
        self._terminal_event.set()
        self._ensure_finalize_task()


    def cancel(self, *, reason: str, category: CancelCategory) -> None:
        self._abort(reason=reason, category=category)


    def _ensure_finalize_task(self) -> asyncio.Task:
        if self._finalize_task is None:
            self._finalize_task = asyncio.create_task(self._finalize_receipt())
        return self._finalize_task


    async def _finalize_receipt(self) -> None:
        if self._receipt is not None:
            return

        # Wait until the producer is cancelled/awaited and the dispatcher has
        # exited so the receipt reflects final accounting.
        pending = [
            task
            for task in (self._producer_task, self._dispatcher_task)
            if task is not None and not task.done()
        ]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

        self._finalize_receipt_now()
        return self._receipt


    def _finalize_receipt_now(self) -> None:
        if self._receipt is not None:
            return

        self._finalized_at = time.time()

        snapshot = self._dispatcher.get_accounting_snapshot()
        completed = self._state is TerminalState.COMPLETED
        produced_at_abort = self._producer_adapter.emitted_tokens

        if self._max_tokens is not None:
            # Known generation cap: prevented tokens are exactly the capped
            # budget that was not generated when generation halted.
            estimated_prevented: Optional[int] = (
                0
                if completed
                else max(0, self._max_tokens - produced_at_abort)
            )
            prevented_lower_bound: Optional[int] = None
        else:
            # No generation cap: prevented tokens cannot be known. Report a
            # documented lower bound: tokens already produced into the
            # speculative buffer that never made it downstream.
            estimated_prevented = None
            prevented_lower_bound = (
                0
                if completed
                else max(0, snapshot.produced - snapshot.committed)
            )

        self._receipt = StreamReceipt(
            stream_id=self.stream_id,
            cancel_reason=self._cancel_reason or "completed",
            cancel_category=self._cancel_category or CancelCategory.USER,
            started_at=self._started_at,
            cancel_requested_at=self._accounting_cutoff_at,
            accounting_cutoff_at=self._accounting_cutoff_at,
            finalized_at=self._finalized_at,
            produced=snapshot.produced,
            committed=snapshot.committed,
            consumed=snapshot.consumed,
            max_tokens=self._max_tokens,
            produced_at_abort=produced_at_abort,
            estimated_prevented=estimated_prevented,
            prevented_lower_bound=prevented_lower_bound,
        )


    async def wait_for_terminal(self) -> StreamReceipt:
        if self._receipt is not None:
            return self._receipt
        await self._terminal_event.wait()
        return await asyncio.shield(self._ensure_finalize_task())


    async def shutdown(self) -> StreamReceipt:
        """
        Authoritative termination.

        - Allows protocol terminal events (EOS / USER cancel) to win
        - Forces SYSTEM abort only if nothing else terminated the session
        - Cancels and awaits all background tasks before returning the receipt
        """

        await asyncio.sleep(0)

        if self._state is TerminalState.RUNNING:
            self._abort(
                reason="shutdown",
                category=CancelCategory.SYSTEM,
            )

        current = asyncio.current_task()
        for task in (self._consumer_watch_task, self._timeout_task):
            if task is not None and task is not current and not task.done():
                task.cancel()

        finalize_task = self._ensure_finalize_task()
        receipt = await asyncio.shield(finalize_task)

        tasks = [
            task
            for task in (
                self._producer_task,
                self._dispatcher_task,
                self._consumer_watch_task,
                self._timeout_task,
            )
            if task is not None and task is not current
        ]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        if self._receipt is None:
            self._finalize_receipt_now()
        return self._receipt
