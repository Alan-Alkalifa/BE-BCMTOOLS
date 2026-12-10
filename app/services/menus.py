"""Whether a menu is switched on (Administration > Menus), for services that act on their own.

Kept apart from Task Management (`tasks.py`) so the RA services that send Sites emails
(`ra/approvals.py`, `ra/bmkg.py`) can ask without importing Task Management, which imports them.
"""

from __future__ import annotations

from ..extensions import db
from ..models import Menu

SITES_MENU = "locations"


def sites_shown() -> bool:
    """Whether the Sites menu is shown (Administration > Menus). Hidden, Sites is out of the Home
    overview and Task Management, and BCM Tools sends no Sites emails (disaster and incident
    approvals, BMKG earthquakes); the buildings waiting for approval stay with RA."""
    active = db.session.scalar(db.select(Menu.is_active).where(Menu.code == SITES_MENU))
    return active is not False
