"""Counters and flags with an expiry, for rate limits and the sign-in lock of unknown IDs.

A fixed-window counter: at most `limit` hits per `window` seconds per key. Uses Redis when
sessions are in Redis (shared by every app instance), else memory (tests, local).

The count and its expiry are set in one round trip (INCR, then EXPIRE NX on every hit), so a
worker that dies in between can't leave a key that never expires and blocks an ID for good.
"""

import time

from flask import current_app, request

PREFIX = "bcm:rate:"
_memory: dict[str, tuple[int, float]] = {}  # key -> (value, expires at, monotonic)


def _redis():
    if current_app.config.get("SESSION_TYPE") == "redis":
        return current_app.config.get("SESSION_REDIS")
    return None


def _memory_get(full: str) -> int:
    value, expires = _memory.get(full, (0, 0.0))
    if expires <= time.monotonic():
        _memory.pop(full, None)
        return 0
    return value


def incr(key: str, window: int) -> int:
    """Add one to `key` and return the new count. The count starts over `window` seconds after
    its first hit."""
    full = PREFIX + key
    client = _redis()
    if client is not None:
        pipe = client.pipeline()
        pipe.incr(full)
        pipe.expire(full, window, nx=True)
        count, _ = pipe.execute()
        return int(count)
    count = _memory_get(full)
    expires = _memory[full][1] if count else time.monotonic() + window
    _memory[full] = (count + 1, expires)
    return count + 1


def hit(key: str, limit: int, window: int = 60) -> bool:
    """Count one hit. False when the key is over its limit."""
    return incr(key, window) <= limit


def flag(key: str, seconds: int) -> None:
    """Set `key` for `seconds`."""
    full = PREFIX + key
    client = _redis()
    if client is not None:
        client.set(full, 1, ex=seconds)
    else:
        _memory[full] = (1, time.monotonic() + seconds)


def is_set(key: str) -> bool:
    full = PREFIX + key
    client = _redis()
    if client is not None:
        return bool(client.exists(full))
    return _memory_get(full) > 0


def clear(key: str) -> None:
    full = PREFIX + key
    client = _redis()
    if client is not None:
        client.delete(full)
    else:
        _memory.pop(full, None)


def reset() -> None:
    _memory.clear()


def client_key(prefix: str) -> str:
    return f"{prefix}:{request.remote_addr or 'unknown'}"
