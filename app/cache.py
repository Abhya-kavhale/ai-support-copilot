"""Cache + rate limiting — Phase 4.

One interface, two backends:

* Redis (redis-py + a reachable REDIS_URL) — shared across
  processes, survives restarts, atomic counters. This is the
  production backend; docker-compose.yml already runs it.
* In-memory fallback — same interface, per-process dicts with
  TTLs. The app MUST work with no Redis installed and no server
  running; get_cache() silently falls back and /health/cache
  tells you which backend is live.

What the cache is used for:
* RAG retrieval results per org+question (TTL 10 min), invalidated
  when a doc in that org is uploaded/deleted/reindexed.
* Analytics summary per org (TTL 60 s), invalidated when tickets,
  asks or agent turns change the numbers.
* Rate-limit counters (fixed windows) — see check_rate_limit().

Why Redis for rate limiting: the in-memory limiter from Phase 2
counted per process, so a second worker (or a restart) reset the
limits. Redis counters are shared by every worker, which is the
whole point. The in-memory fallback keeps local dev working with
zero setup — it is honest about being single-process (see README).
"""
import hashlib
import json
import os
import time

from .config import REDIS_URL

RAG_TTL_SECONDS = 600          # 10 min per org+question
ANALYTICS_TTL_SECONDS = 60     # 60 s per org


def _now() -> float:
    return time.time()


class MemoryCache:
    """Per-process cache. Same interface as RedisCache."""

    backend = "memory"

    def __init__(self):
        self._store: dict[str, tuple[object, float | None]] = {}
        self.hits = 0
        self.misses = 0

    def _expired(self, key: str) -> bool:
        item = self._store.get(key)
        if item is None:
            return True
        _, exp = item
        if exp is not None and _now() > exp:
            del self._store[key]
            return True
        return False

    def get(self, key: str):
        if self._expired(key):
            self.misses += 1
            return None
        self.hits += 1
        return self._store[key][0]

    def set(self, key: str, value, ttl: int | None = None) -> None:
        exp = _now() + ttl if ttl else None
        self._store[key] = (value, exp)

    def delete(self, key: str) -> None:
        self._store.pop(key, None)

    def delete_prefix(self, prefix: str) -> int:
        doomed = [k for k in self._store if k.startswith(prefix)]
        for k in doomed:
            del self._store[k]
        return len(doomed)

    def incr(self, key: str, window: int) -> tuple[int, int]:
        """Fixed-window counter. Returns (count, seconds_left)."""
        if self._expired(key):
            self._store[key] = (1, _now() + window)
            return 1, window
        count, exp = self._store[key]
        count = int(count) + 1
        self._store[key] = (count, exp)
        return count, max(0, int(exp - _now()))

    def reset_counters(self) -> None:
        self.hits = 0
        self.misses = 0

    def reset_all(self) -> None:
        self._store.clear()
        self.reset_counters()

    def ping(self) -> bool:
        return True


class RedisCache:
    """Redis-backed cache. `client` is any redis-py compatible
    client (real redis.Redis, or fakeredis in tests)."""

    backend = "redis"

    def __init__(self, client):
        self._client = client
        self.hits = 0
        self.misses = 0

    def get(self, key: str):
        raw = self._client.get(key)
        if raw is None:
            self.misses += 1
            return None
        self.hits += 1
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, TypeError, ValueError):
            return raw

    def set(self, key: str, value, ttl: int | None = None) -> None:
        raw = json.dumps(value, default=str)
        if ttl:
            self._client.setex(key, ttl, raw)
        else:
            self._client.set(key, raw)

    def delete(self, key: str) -> None:
        self._client.delete(key)

    def delete_prefix(self, prefix: str) -> int:
        count = 0
        for key in self._client.scan_iter(match=f"{prefix}*"):
            self._client.delete(key)
            count += 1
        return count

    def incr(self, key: str, window: int) -> tuple[int, int]:
        count = int(self._client.incr(key))
        if count == 1:
            self._client.expire(key, window)
        ttl = self._client.ttl(key)
        return count, max(0, int(ttl)) if ttl and ttl > 0 else window

    def reset_counters(self) -> None:
        self.hits = 0
        self.misses = 0

    def reset_all(self) -> None:
        # Only our own keyspace — never FLUSHDB on a shared Redis.
        for prefix in ("rag:", "analytics:", "rl:"):
            self.delete_prefix(prefix)
        self.reset_counters()

    def ping(self) -> bool:
        try:
            return bool(self._client.ping())
        except Exception:
            return False


_cache = None


def get_cache():
    """Singleton: Redis if REDIS_URL answers a ping, else memory.
    Any failure (no redis-py installed, no server, wrong URL)
    falls back to memory — the app never crashes for cache."""
    global _cache
    if _cache is not None:
        return _cache
    url = os.environ.get("REDIS_URL", REDIS_URL)
    try:
        import redis as redis_lib

        client = redis_lib.Redis.from_url(
            url, socket_connect_timeout=0.5, socket_timeout=0.5,
            decode_responses=True,
        )
        if client.ping():
            _cache = RedisCache(client)
            return _cache
    except Exception:
        pass
    _cache = MemoryCache()
    return _cache


def reset_cache_singleton() -> None:
    """Tests only: forget the singleton so the next get_cache()
    re-detects the backend (e.g. after REDIS_URL changes)."""
    global _cache
    _cache = None


# ---------- Key helpers ----------

def rag_key(org_id: int, question: str) -> str:
    norm = " ".join(question.lower().split())
    digest = hashlib.sha256(norm.encode()).hexdigest()[:16]
    return f"rag:{org_id}:{digest}"


def analytics_key(org_id: int) -> str:
    return f"analytics:{org_id}"


def invalidate_org_rag(org_id: int) -> int:
    """Drop every cached RAG answer for an org — call it whenever
    that org's docs change, or the copilot would answer from
    stale passages."""
    return get_cache().delete_prefix(f"rag:{org_id}:")


def invalidate_analytics(org_id: int) -> None:
    get_cache().delete(analytics_key(org_id))


def reset_rate_limits() -> None:
    """Clear every rate-limit counter (tests + eval)."""
    get_cache().delete_prefix("rl:")


# ---------- Rate limiting (on the cache layer) ----------

class RateLimitExceeded(Exception):
    def __init__(self, retry_after: int):
        self.retry_after = retry_after
        super().__init__(f"Rate limit exceeded — retry after {retry_after}s")


ASK_LIMIT, ASK_WINDOW = 10, 60        # 10 copilot questions / user / minute
TICKET_LIMIT, TICKET_WINDOW = 30, 3600  # 30 ticket creates / user / hour


def check_rate_limit(user_id: int, kind: str = "ask") -> None:
    """Fixed-window limit backed by the cache (Redis when it is
    there, memory otherwise). Raises RateLimitExceeded."""
    if kind == "ticket":
        limit, window = TICKET_LIMIT, TICKET_WINDOW
    else:
        limit, window = ASK_LIMIT, ASK_WINDOW
    cache = get_cache()
    count, ttl = cache.incr(f"rl:{kind}:{user_id}", window)
    if count > limit:
        raise RateLimitExceeded(retry_after=max(1, ttl))
