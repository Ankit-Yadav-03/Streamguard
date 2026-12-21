from dataclasses import dataclass
from enum import Enum
from typing import Optional


class CancelCategory(str, Enum):
    USER = "user"
    POLICY = "policy"
    SYSTEM = "system"


@dataclass(frozen=True)
class StreamReceipt:
    """
    Per-stream accounting receipt.

    Fields:
    - produced / committed / consumed: authoritative dispatcher token counts
      (``produced >= committed >= consumed``).
    - max_tokens: the generation cap configured for the stream, if known.
    - produced_at_abort: number of tokens the producer had emitted up to the
      cancellation/terminal cutoff (adapter counter).
    - estimated_prevented: set ONLY when ``max_tokens`` is known. On abort it
      is ``max(0, max_tokens - produced_at_abort)``, the tokens the capped
      producer would not generate because generation halted. On clean
      completion it is 0 (nothing was prevented). It is ``None`` when
      ``max_tokens`` is unknown because the prevented count is unknowable.
    - prevented_lower_bound: set ONLY when ``max_tokens`` is unknown. It is
      ``max(0, produced - committed)`` on abort: tokens the producer already
      emitted into the speculative buffer that were never committed
      downstream. Without a known generation cap the true number of tokens
      prevented cannot be computed, and this is a documented lower-bound
      proxy for dropped generation work (0 on clean completion). It is
      ``None`` when ``max_tokens`` is known.
    """

    stream_id: str
    cancel_reason: str
    cancel_category: CancelCategory

    started_at: float
    cancel_requested_at: Optional[float]
    accounting_cutoff_at: Optional[float]
    finalized_at: float

    produced: int
    committed: int
    consumed: int

    max_tokens: Optional[int]
    produced_at_abort: int
    estimated_prevented: Optional[int]
    prevented_lower_bound: Optional[int]
