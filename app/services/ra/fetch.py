"""One read from an outside service with a limit on the whole of it.

`urlopen`'s timeout is per connection attempt and per read: a host with several addresses that
don't answer takes it several times over, longer than gunicorn lets a request run (60 s). A
user waiting on a page must get the "can't be reached" answer instead.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any
from urllib.request import Request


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
