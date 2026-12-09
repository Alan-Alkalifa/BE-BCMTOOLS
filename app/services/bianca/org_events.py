"""Events of Administration > Organization structure that another module may act on.

The reminder module (not ours) can send an email here; until it does, each event is only in the
audit log, and the page shows the count (KPI "Waiting confirmation").
"""

from ...models import OrganizationImport, User
from ..admin import audit


def import_pending(imp: OrganizationImport, actor: User | None) -> None:
    """An HR or LDAP unit list was uploaded and waits for someone to confirm or discard it."""
    audit.record(
        "admin.organization.import_pending",
        actor,
        target=imp,
        detail={"source": imp.source, "file": imp.file_name, "counts": imp.counts},
    )
