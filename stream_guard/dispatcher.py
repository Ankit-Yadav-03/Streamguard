import asyncio
from enum import Enum, auto
from dataclasses import dataclass

from stream_guard.cancellable_queue import cancellable_get
from stream_guard.producer import (
    ProducerEvent,
    ProducerToken,
    ProducerDone,
    ProducerAborted,
)
from stream_guard.chunk_writer import ChunkWriter
from stream_guard.observability.metrics import (
    tokens_committed,
    tokens_consumed,
)


# ============================================================
# Dispatcher FSM States
# ============================================================

class DispatcherState(Enum):
    INIT = auto()
    STREAMING = auto()
    FINALIZING = auto()
    DRAINING = auto()
    COMPLETING = auto()
    COMPLETED = auto()
    ABORTED = auto()


# ============================================================
# Accounting (AUTHORITATIVE)
# ============================================================

@dataclass(frozen=True)
class AccountingSnapshot:
    produced: int
    committed: int
    consumed: int


@dataclass
class _Accounting:
    produced: int = 0
    committed: int = 0
    consumed: int = 0


# ============================================================
# Dispatcher
# ============================================================

class Dispatcher:
    """
    Protocol-authoritative dispatcher with accounting hooks.

    Buffering bounds:
    - speculative buffer: at most ``speculative_buffer_limit`` tokens; payload
      bytes are checked against ``max_buffer_bytes`` before pulling the next
      event, so a single token may overshoot the byte limit by at most that
      token's UTF-8 payload size.
    - committed-but-unacked tokens: at most ``max_inflight_commits``.
    - when no more buffer/in-flight capacity is available the dispatcher waits
      for consumer ACKs instead of pulling more events; the bounded event queue
      then blocks the producer.
    """

    def __init__(
        self,
        *,
        event_q: asyncio.Queue[ProducerEvent],
        writer: ChunkWriter,
        ack_q: asyncio.Queue[int],
        cancel_event: asyncio.Event,
        speculative_buffer_limit: int,
        max_inflight_commits: int,
        max_buffer_bytes: int = 1_000_000,
    ):
        if speculative_buffer_limit < 1:
            raise ValueError("speculative_buffer_limit must be >= 1")
        if max_inflight_commits < 1:
            raise ValueError("max_inflight_commits must be >= 1")
        if max_buffer_bytes < 1:
            raise ValueError("max_buffer_bytes must be >= 1")

        self._state = DispatcherState.INIT
        self._event_q = event_q
        self._writer = writer
        self._ack_q = ack_q
        self._cancel_event = cancel_event

        self._buffer: list[str] = []
        self._buffer_bytes = 0
        self._unread_committed = 0

        self._spec_limit = speculative_buffer_limit
        self._max_buffer_bytes = max_buffer_bytes
        self._max_inflight = max_inflight_commits

        self._accounting = _Accounting()
        self._eos_emitted = False


    # ========================================================
    # Public Entry
    # ========================================================

    async def run(self) -> None:
        self._enter(DispatcherState.STREAMING)

        try:
            while self._state not in (
                DispatcherState.COMPLETED,
                DispatcherState.ABORTED,
            ):
                if self._cancel_event.is_set():
                    self._enter(DispatcherState.ABORTED)
                    break

                if self._state == DispatcherState.STREAMING:
                    await self._streaming_step()

                elif self._state == DispatcherState.FINALIZING:
                    await self._finalize()
                    if self._cancel_event.is_set():
                        self._enter(DispatcherState.ABORTED)
                        break
                    self._enter(DispatcherState.DRAINING)

                elif self._state == DispatcherState.DRAINING:
                    await self._drain_step()

                elif self._state == DispatcherState.COMPLETING:
                    await self._emit_eos()
                    self._enter(DispatcherState.COMPLETED)

                else:
                    raise RuntimeError(f"Invalid dispatcher state {self._state}")
        except asyncio.CancelledError:
            if self._cancel_event.is_set() and self._state not in (
                DispatcherState.COMPLETED,
                DispatcherState.ABORTED,
            ):
                self._enter(DispatcherState.ABORTED)
            else:
                raise

        # Tokens already delivered to the consumer have their ACKs queued;
        # fold them into accounting even when the stream aborted.
        self._apply_acks_nowait()
        self._assert_invariants()


    # ========================================================
    # Queue helpers (cancellation-aware waits)
    # ========================================================

    async def _next_event(self) -> ProducerEvent:
        if not self._event_q.empty():
            event = self._event_q.get_nowait()
        else:
            event = await cancellable_get(
                queue=self._event_q,
                cancel_event=self._cancel_event,
            )
        self._event_q.task_done()
        return event

    async def _next_ack(self) -> int:
        if not self._ack_q.empty():
            n = self._ack_q.get_nowait()
        else:
            n = await cancellable_get(
                queue=self._ack_q,
                cancel_event=self._cancel_event,
            )
        self._ack_q.task_done()
        return n


    # ========================================================
    # FSM Steps
    # ========================================================

    def _buffer_at_limit(self) -> bool:
        return (
            len(self._buffer) >= self._spec_limit
            or self._buffer_bytes >= self._max_buffer_bytes
        )

    async def _streaming_step(self) -> None:
        self._apply_acks_nowait()

        # Buffer is full and committed/unacked tokens are at the in-flight
        # limit: do not pull more producer events until the consumer ACKs.
        while (
            self._buffer_at_limit()
            and self._unread_committed >= self._max_inflight
        ):
            if self._cancel_event.is_set():
                return
            n = await self._next_ack()
            self._on_consume(n)

        await self._maybe_commit_streaming()
        if self._buffer_at_limit():
            # Nothing else can be committed yet; loop will wait for ACKs.
            return

        event = await self._next_event()

        if isinstance(event, ProducerToken):
            self._on_token(event)

        elif isinstance(event, ProducerDone):
            self._enter(DispatcherState.FINALIZING)

        elif isinstance(event, ProducerAborted):
            self._cancel_event.set()
            self._enter(DispatcherState.ABORTED)

        else:
            raise RuntimeError(f"Unknown producer event {event}")

        await self._maybe_commit_streaming()


    async def _finalize(self) -> None:
        # Commit every remaining buffered token while respecting the
        # max-inflight bound; wait for consumer ACKs if the pipeline is full.
        while self._buffer:
            if self._cancel_event.is_set():
                return
            self._apply_acks_nowait()
            room = self._max_inflight - self._unread_committed
            if room <= 0:
                n = await self._next_ack()
                self._on_consume(n)
                continue
            await self._commit(min(len(self._buffer), room))


    async def _drain_step(self) -> None:
        self._apply_acks_nowait()
        while self._accounting.consumed < self._accounting.committed:
            n = await self._next_ack()
            self._on_consume(n)
        self._enter(DispatcherState.COMPLETING)


    # ========================================================
    # Token / Commit Logic
    # ========================================================

    def _on_token(self, event: ProducerToken) -> None:
        self._accounting.produced += 1
        self._buffer.append(event.value)
        self._buffer_bytes += len(event.value.encode("utf-8"))


    async def _maybe_commit_streaming(self) -> None:
        if (
            self._buffer_at_limit()
            and self._unread_committed < self._max_inflight
        ):
            to_commit = min(
                len(self._buffer),
                self._max_inflight - self._unread_committed,
            )
            await self._commit(to_commit)


    async def _commit(self, n: int) -> None:
        if n <= 0:
            return
        chunks = self._buffer[:n]
        del self._buffer[:n]
        self._buffer_bytes -= sum(
            len(chunk.encode("utf-8")) for chunk in chunks
        )

        result = await self._writer.write_committed(chunks)
        # Writers may report how many chunks were actually queued when
        # cancelled under backpressure; custom writers may return None.
        written = len(chunks) if result is None else result
        if not isinstance(written, int) or written < 0 or written > len(chunks):
            raise RuntimeError(
                f"Writer reported invalid committed count {written!r}"
            )

        self._accounting.committed += written
        self._unread_committed += written
        tokens_committed.inc(written)

        if written < len(chunks):
            # The writer stopped early because cancellation interrupted a
            # blocked write. Remaining tokens are dropped and the dispatcher
            # must exit.
            self._cancel_event.set()


    def _apply_acks_nowait(self) -> None:
        while not self._ack_q.empty():
            n = self._ack_q.get_nowait()
            self._ack_q.task_done()
            self._on_consume(n)


    def _on_consume(self, n: int) -> None:
        self._accounting.consumed += n
        self._unread_committed -= n
        if self._unread_committed < 0:
            raise RuntimeError("Consumed more than committed")

        tokens_consumed.inc()


    # ========================================================
    # EOS
    # ========================================================

    async def _emit_eos(self) -> None:
        if self._eos_emitted:
            raise RuntimeError("EOS already emitted")

        await self._writer.write_eos()
        self._eos_emitted = True


    # ========================================================
    # Accounting Hook (READ-ONLY)
    # ========================================================

    def get_accounting_snapshot(self) -> AccountingSnapshot:
        """
        Returns an immutable snapshot of accounting state.
        Safe to call only after terminal state.
        """
        return AccountingSnapshot(
            produced=self._accounting.produced,
            committed=self._accounting.committed,
            consumed=self._accounting.consumed,
        )


    # ========================================================
    # FSM
    # ========================================================

    def _enter(self, new_state: DispatcherState) -> None:
        self._validate_transition(self._state, new_state)
        self._state = new_state


    def _validate_transition(self, old: DispatcherState, new: DispatcherState) -> None:
        legal = {
            DispatcherState.INIT: {DispatcherState.STREAMING},
            DispatcherState.STREAMING: {
                DispatcherState.FINALIZING,
                DispatcherState.ABORTED,
            },
            DispatcherState.FINALIZING: {
                DispatcherState.DRAINING,
                DispatcherState.ABORTED,
            },
            DispatcherState.DRAINING: {
                DispatcherState.COMPLETING,
                DispatcherState.ABORTED,
            },
            DispatcherState.COMPLETING: {
                DispatcherState.COMPLETED,
                DispatcherState.ABORTED,
            },
        }

        if old in legal and new in legal[old]:
            return

        if old in (DispatcherState.COMPLETED, DispatcherState.ABORTED):
            raise RuntimeError(f"Illegal transition from terminal state {old}")

        raise RuntimeError(f"Illegal transition {old} → {new}")


    # ========================================================
    # Invariants
    # ========================================================

    def _assert_invariants(self) -> None:
        a = self._accounting
        if not (a.produced >= a.committed >= a.consumed):
            raise RuntimeError(f"Accounting invariant violated: {a}")
        if self._unread_committed != a.committed - a.consumed:
            raise RuntimeError(
                "In-flight accounting mismatch: "
                f"{self._unread_committed} != {a.committed - a.consumed}"
            )
