# Retry with exponential backoff (Phase 5).
#
# Used around the LLM seam (app/llm.py: OpenAIClient._chat) so a
# transient provider failure — a dropped connection, a 429, a 5xx —
# is retried instead of failing the request outright. The pattern
# is deliberately small and dependency-free:
#
#   retry_with_backoff(fn, max_attempts=3, base_delay=0.5)
#
# Attempt 1 runs immediately; on a retryable error it sleeps
# base_delay, then 2x, then 4x (capped at max_delay), with a
# little jitter so many clients don't retry in lock-step. After
# max_attempts the LAST error is re-raised — the caller decides
# what "give up" means (for the LLM seam: fall back to the local
# extractive client, never crash).
#
# What counts as retryable is the caller's choice via
# `retryable(exc)`. The default retries only errors the caller
# marks as transient: pass retryable=lambda e: isinstance(e,
# urllib.error.URLError) for network calls. A 4xx from the
# provider, a bad API key, or a validation error is NOT retryable
# — retrying it would fail the same way three times and waste
# the user's time. The LLM client classifies HTTP status codes
# itself (429/5xx -> retryable, anything else -> not).

import random
import time
from typing import Callable, TypeVar

T = TypeVar("T")


def retry_with_backoff(
    fn: Callable[[], T],
    *,
    max_attempts: int = 3,
    base_delay: float = 0.5,
    max_delay: float = 8.0,
    retryable: Callable[[BaseException], bool] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> T:
    """Call fn(); on a retryable error, retry with exponential
    backoff. Raises the last error once max_attempts is spent.
    max_attempts=1 means "try once, never retry"."""
    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")
    attempts = 0
    while True:
        attempts += 1
        try:
            return fn()
        except BaseException as exc:  # noqa: BLE001 — re-raised below
            is_retryable = retryable(exc) if retryable else True
            if not is_retryable or attempts >= max_attempts:
                raise
            delay = min(base_delay * (2 ** (attempts - 1)), max_delay)
            # Jitter: +-25% so concurrent clients don't synchronise.
            delay *= random.uniform(0.75, 1.25)
            sleep_fn(delay)
