"""RA permissions (granted to roles in Administration > Roles and permissions).

Head office (RA) and branches (RA Branch) are granted separately:

- ra.access / ra_branch.access: see the RA (RA Branch) menus, open its assessments and its
  buildings (branches); sign off an assessment when assigned as its signer.
- ra.edit / ra_branch.edit: create and edit its buildings (branches) and assessments; delete
  what you created.
- ra.manage / ra_branch.manage: BCM admin for that side: delete any of its locations or
  assessments, change a signer or approve on a signer's behalf, return or reopen an RA.
- ra.monitor / ra_branch.monitor: see every RA of that side in Monitoring and work on any
  location's annual review (like scca.monitor). Without it, Monitoring shows the RAs the user
  takes part in and what their access scope opens (services/ra/scope.py).

The Sites module (Buildings, the building map, disasters and incidents, their guidebooks) has
its own permissions (sites.*), so they can be given to anyone:

- sites.access: see the Sites menu and read every building and branch, the map, the
  disasters and the guidebook. Without it, RA (RA Branch) access still opens the buildings
  (branches) of its side read-only, for the RA pages that link there, but not the menu.

- ra.manage or ra_branch.manage: edit the disaster and incident guidebooks, delete a disaster
  or an incident.
- sites.disaster.declare / sites.incident.declare: declare a disaster / an incident (a crisis
  is a disaster or an incident by its hazard). Declaring alone doesn't change it afterwards.
- sites.disaster.update / sites.incident.update: update, close and reopen disasters / incidents.
- sites.approve: approve or reject a new building, a building's deactivation and a
  declared disaster, when someone else asked for it (four-eyes, like the configuration).
"""

ACCESS = "ra.access"
EDIT = "ra.edit"
MANAGE = "ra.manage"
BRANCH_ACCESS = "ra_branch.access"
BRANCH_EDIT = "ra_branch.edit"
BRANCH_MANAGE = "ra_branch.manage"
# Declare, by the crisis type (its hazard's).
DECLARE = {"disaster": "sites.disaster.declare", "incident": "sites.incident.declare"}
ANY_DECLARE = tuple(DECLARE.values())
# Update, close and reopen, by the crisis type.
UPDATE = {"disaster": "sites.disaster.update", "incident": "sites.incident.update"}
ANY_UPDATE = tuple(UPDATE.values())
APPROVE = "sites.approve"
# Administration > Master building, where a building waiting for approval is reviewed.
MASTER = "sites.master"
LOCATION = "sites.access"

MONITOR = "ra.monitor"
BRANCH_MONITOR = "ra_branch.monitor"

# kind -> level -> permission code
PERMISSIONS = {
    "head_office": {"access": ACCESS, "edit": EDIT, "manage": MANAGE, "monitor": MONITOR},
    "branch": {
        "access": BRANCH_ACCESS,
        "edit": BRANCH_EDIT,
        "manage": BRANCH_MANAGE,
        "monitor": BRANCH_MONITOR,
    },
}
ANY_ACCESS = (ACCESS, BRANCH_ACCESS)
ANY_EDIT = (EDIT, BRANCH_EDIT)
ANY_MANAGE = (MANAGE, BRANCH_MANAGE)
# Reading the Sites module: its own permission, or an RA side's access.
LOCATION_READ = (LOCATION, ACCESS, BRANCH_ACCESS)

NO_ACCESS = {
    "head_office": "You don't have access to RA (head office).",
    "branch": "You don't have access to RA Branch.",
}


def code(kind: str, level: str = "access") -> str:
    return PERMISSIONS[kind][level]


def can(permissions, kind: str, level: str = "access") -> bool:
    return code(kind, level) in (permissions or ())


def kinds(permissions, level: str = "access") -> tuple[str, ...]:
    """The kinds (head_office, branch) the permissions open at `level`. The pseudo level
    "location" is reading the Sites module: every kind with sites.access, otherwise the
    sides the user has RA access to."""
    return tuple(kind for kind in PERMISSIONS if allows(permissions, kind, level))


def allows(permissions, kind: str, level: str = "access") -> bool:
    """`can`, plus the "location" level (reading a building or branch of `kind`)."""
    if level == "location":
        return LOCATION in (permissions or ()) or can(permissions, kind, "access")
    return can(permissions, kind, level)


def signer_problem(user, kind: str) -> str | None:
    """Why `user` can't be the LIC, LICOM or a signer of a `kind` RA, or None: they need that
    side's access (RA or RA Branch)."""
    from ..admin import rbac

    if user is None or not user.is_active:
        return "Choose a BCM Tools user."
    if not can(rbac.permission_codes(user), kind):
        side = "RA Branch" if kind == "branch" else "RA"
        return f"Choose a user with {side} access."
    return None


def is_manager(permissions, kind: str | None = None) -> bool:
    """BCM admin of `kind` (ra.manage / ra_branch.manage); of either side when kind is None."""
    if kind is None:
        return any(code in (permissions or ()) for code in ANY_MANAGE)
    return can(permissions, kind, "manage")
