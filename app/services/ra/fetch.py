"""One read from an outside service with a limit on the whole of it.

`urlopen`'s timeout is per connection attempt and per read: a host with several addresses that
don't answer takes it several times over, longer than gunicorn lets a request run (60 s). A
user waiting on a page must get the "can't be reached" answer instead.
"""

from __future__ import annotations

import http.client
import json
import threading
import urllib.error
from collections.abc import Callable
from typing import Any
from urllib.request import Request


class Failed(Exception):
    """A service gave no usable answer. The message is the reason, for the log: it never holds
    the address asked, which can carry a key. `retry`: another service may be asked instead (a
    network error, a timeout, 429, 5xx or an answer that can't be read)."""

    def __init__(self, reason: str, retry: bool = True, wait: int | None = None):
        super().__init__(reason)
        self.retry = retry
        # Seconds the service asked to wait (a 429's Retry-After), when it said.
        self.wait = wait


class Refused(Failed):
    """The service refused the key (401 or 403): asking again, or elsewhere, hides that."""

    def __init__(self, reason: str):
        super().__init__(reason, retry=False)


def read(opener: Callable[..., Any], request: Request, seconds: float, max_bytes: int) -> bytes:
    """The first `max_bytes + 1` bytes of the answer (one byte more tells a caller it was too
    large), or TimeoutError after `seconds` in all. Other errors are the opener's own. An
    abandoned read ends by itself when its socket times out."""
    outcome: dict[str, Any] = {}

    def run() -> None:
        try:
            with opener(request, timeout=seconds) as response:
                outcome["body"] = response.read(max_bytes + 1)
        except Exception as error:  # noqa: BLE001 (raised again in the caller's thread)
            outcome["error"] = error

    reader = threading.Thread(target=run, daemon=True)
    reader.start()
    reader.join(seconds)
    if "error" in outcome:
        raise outcome["error"]
    if "body" not in outcome:
        raise TimeoutError("timed out")
    return outcome["body"]


def _retry_after(error: urllib.error.HTTPError) -> int | None:
    """The seconds a 429 asks to wait (Retry-After as a number), else None."""
    value = (error.headers.get("Retry-After") if error.headers else None) or ""
    return int(value) if value.strip().isdigit() else None


def read_json(opener: Callable[..., Any], request: Request, seconds: float, max_bytes: int) -> dict:
    """The answer as a JSON object, read within `seconds` in all. Raises Failed or Refused."""
    try:
        body = read(opener, request, seconds, max_bytes)
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            raise Refused(f"HTTP {error.code}") from None
        raise Failed(
            f"HTTP {error.code}", error.code == 429 or error.code >= 500, _retry_after(error)
        ) from None
    except http.client.InvalidURL:
        # Its text is the address.
        raise Failed("the address is not valid", retry=False) from None
    except (OSError, http.client.HTTPException) as error:
        # URLError, a timeout, an unreachable network or a connection closed midway.
        raise Failed(str(getattr(error, "reason", error)) or type(error).__name__) from None
    if len(body) > max_bytes:
        raise Failed("the answer is too large")
    try:
        answer = json.loads(body)
    except ValueError:
        raise Failed("the answer is not the expected JSON") from None
    if not isinstance(answer, dict):
        raise Failed("the answer is not the expected JSON")
    return answer
