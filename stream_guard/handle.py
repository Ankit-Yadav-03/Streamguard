import asyncio
from dataclasses import dataclass
from enum import Enum, auto
from typing import Callable, Optional

from stream_guard.eos_protocol import EOS
from stream_guard.cancellable_queue import cancellable_get


# ============================================================
# Consumer Completion Events (INTERNAL)
# ============================================================

class ConsumerEventType(Enum):
    CONSUMED = auto()
    EOS_OBSERVED = auto()
    CANCELLED = auto()


@dataclass(frozen=True)
class ConsumerConsumed:
    count: int


@dataclass(frozen=True)
class ConsumerEOSObserved:
    pass


@dataclass(frozen=True)
class ConsumerCancelled:
    reason: str


ConsumerEvent = (
    ConsumerConsumed
    | ConsumerEOSObserved
    | ConsumerCancelled
)


# ============================================================
# Stream Handle (Consumer Adapter)
# ============================================================

class StreamHandle:
    """
    Consumer-facing stream handle.

    Responsibilities:
    - Deliver committed tokens to the client
    - ACK token delivery explicitly
    - Observe EOS exactly once
    - Report completion to the session/dispatcher
    - Never infer completion
    """

    def __init__(
        self,
        *,
        stream_id: str,
        committed_q: asyncio.Queue[str],
        ack_q: asyncio.Queue[int],
        consumer_event_q: asyncio.Queue[ConsumerEvent],
        cancel_event: asyncio.Event,
        on_disconnect: Optional[Callable[[], None]] = None,
    ):
        self.stream_id = stream_id
        self._committed_q = committed_q
        self._ack_q = ack_q
        self._consumer_event_q = consumer_event_q
        self._cancel_event = cancel_event
        self._on_disconnect = on_disconnect

        self._eos_seen = False
        self._disconnect_notified = False


    # ========================================================
    # Public API
    # ========================================================

    def _notify_cancelled(self, reason: str) -> None:
        if self._eos_seen or self._disconnect_notified:
            return
        self._disconnect_notified = True
        self._consumer_event_q.put_nowait(ConsumerCancelled(reason=reason))


    async def read(self) -> Optional[str]:
        """
        Read the next token.

        Returns:
        - str token on normal delivery
        - None on clean end-of-stream (EOS observed)

        Raises:
        - asyncio.CancelledError if cancelled before EOS, including while
          blocked waiting for the next committed token
        """

        # Cancellation before EOS is NOT completion
        if self._cancel_event.is_set() and not self._eos_seen:
            self._notify_cancelled("cancelled_before_eos")
            raise asyncio.CancelledError("Stream cancelled")

        try:
            if not self._committed_q.empty():
                item = self._committed_q.get_nowait()
            else:
                item = await cancellable_get(
                    queue=self._committed_q,
                    cancel_event=self._cancel_event,
                )
        except asyncio.CancelledError:
            if self._cancel_event.is_set() and not self._eos_seen:
                self._notify_cancelled("cancelled_before_eos")
            raise asyncio.CancelledError("Stream cancelled")

        self._committed_q.task_done()

        # ----------------------------------------------------
        # EOS PATH (STRUCTURALLY NON-ACKABLE)
        # ----------------------------------------------------
        if item is EOS:
            if self._eos_seen:
                raise RuntimeError("EOS observed more than once")

            self._eos_seen = True

            await self._consumer_event_q.put(
                ConsumerEOSObserved()
            )

            # EOS is NOT ACKed
            return None

        # ----------------------------------------------------
        # TOKEN PATH
        # ----------------------------------------------------
        await self._ack_q.put(1)

        await self._consumer_event_q.put(
            ConsumerConsumed(count=1)
        )

        return item


    def signal_disconnect(self) -> None:
        """
        Client disconnect intent.

        Sets the cancellation event (waking any blocked read) and, when wired
        to a session, immediately triggers session abort + receipt finalization.
        """
        if self._eos_seen:
            return
        self._cancel_event.set()
        if self._on_disconnect is not None:
            self._disconnect_notified = True
            self._on_disconnect()
        else:
            self._notify_cancelled("client_disconnected")
