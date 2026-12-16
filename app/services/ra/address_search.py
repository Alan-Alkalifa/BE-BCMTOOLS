"""Find an address on the map, for a new building's pin ("Search the address", "Use the
address" on the Building location tab). The answer comes from Geoapify's geocoding (the same
service and key as the nearby emergency places), one credit a search, counted with every other
Geoapify call of the day: no search once the day's credits (GEOAPIFY_DAILY_CREDITS) are used.
Without the key the search is off. A failure is logged and the user places the pin by hand.
"""

from __future__ import annotations

import logging

from flask import current_app

from . import emergency_places, fetch, geoapify

log = logging.getLogger(__name__)

# The text searched, at most (an address line with its city).
TEXT_LIMIT = 300

OFF = "Searching addresses isn't available. Place the pin on the map, or type its coordinates."
USED_UP = (
    "Address searches are used up for today. Place the pin on the map, or type its coordinates."
)
UNREACHABLE = (
    "The address search isn't answering right now. Place the pin on the map, or type its"
    " coordinates."
)


class Unavailable(Exception):
    """No search now: the message says what the user can do instead."""


def search(text: str) -> list[dict]:
    """Up to five places for `text` ({"label", "lat", "lng"}), best first; [] when none."""
    text = " ".join(text.split())[:TEXT_LIMIT]
    if not text:
        return []
    if not emergency_places.has_key():
        raise Unavailable(OFF)
    config = current_app.config
    if emergency_places.credits_today() + 1 > config["GEOAPIFY_DAILY_CREDITS"]:
        raise Unavailable(USED_UP)
    try:
        found = geoapify.find_address(text, config["GEOAPIFY_TIMEOUT_SECONDS"])
    except fetch.Failed as error:
        log.warning("Address search failed: %s", error)
        raise Unavailable(UNREACHABLE) from None
    finally:
        emergency_places.spend(1)
    return found
