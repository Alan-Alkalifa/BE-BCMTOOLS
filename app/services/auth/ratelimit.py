"""A fixed-window counter: at most `limit` hits per `window` seconds per key.

Uses Redis when sessions are in Redis (shared by every app instance), else memory.
"""

import time

from flask import current_app, request

_memory: dict[str, tuple[int, float]] = {}


def hit(key: str, limit: int, window: int = 60) -> bool:
    """Count one hit. False when the key is over its limit."""
    full = f"bcm:rate:{key}"
    client = (
        current_app.config.get("SESSION_REDIS")
        if current_app.config.get("SESSION_TYPE") == "redis"
        else None
    )
    if client is not None:
        count = client.incr(full)
        if count == 1:
            client.expire(full, window)
        return count <= limit
    now = time.monotonic()
    count, start = _memory.get(full, (0, now))
    if now - start >= window:
        count, start = 0, now
    _memory[full] = (count + 1, start)
    return count + 1 <= limit


def reset() -> None:
    _memory.clear()


def client_key(prefix: str) -> str:
    return f"{prefix}:{request.remote_addr or 'unknown'}"
