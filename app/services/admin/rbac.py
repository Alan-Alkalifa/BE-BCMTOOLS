"""Permission catalogue, default roles and menus, and the permission checks.

Permission codes are `module.action` and live here, in code: admins grant them to roles but
cannot invent new ones. `sync()` (run by `flask rbac sync` on every deploy) adds missing
permissions, system roles and menus without touching what admins changed.
"""

from __future__ import annotations

from dataclasses import dataclass

from ...extensions import db
from ...models import Menu, Permission, Role, User, UserRole

PERMISSIONS: dict[str, tuple[str, str]] = {
    "scca.access": ("scca", "See the SCCA menu and open the SCCAs you take part in"),
    "scca.create": ("scca", "Create a new assessment"),
    "scca.view_all": ("scca", "Open and list every SCCA"),
    "scca.report.download": ("scca", "Download the PDF and Excel of final SCCAs"),
    "scca.monitor": (
        "scca",
        "See every SCCA in Monitoring (without it, Monitoring shows only the user's own SCCAs)",
    ),
    "scca.approval.manage": (
        "scca",
        "Use the BCM approval board: nudge, reassign a step, approve on behalf",
    ),
    "scca.settings.manage": ("scca", "Edit the SCCA reminder, escalation and renewal rules"),
    "scca.config.view": (
        "scca",
        "Read the SCCA configuration: lists, questions, guides, sign-off steps, formula",
    ),
    "scca.config.manage": (
        "scca",
        "Edit the draft SCCA configuration version and request its publish",
    ),
    "scca.config.publish": (
        "scca",
        "Approve the publish of a SCCA configuration version requested by someone else",
    ),
    "scca.application.view": (
        "scca",
        "Read Administration > Applications, the application master",
    ),
    "scca.application.manage": (
        "scca",
        "Add, edit and deactivate applications in Administration > Applications",
    ),
    "scca.migrate": (
        "scca",
        "Bring signed SCCA workbooks into BCM Tools (Administration > SCCA migration)",
    ),
    "scca.window.exception": (
        "scca",
        "Open one application for one reason outside the assessment windows (window exceptions)",
    ),
    "scca.control_center.view": (
        "scca",
        "Open the BCM Control Center: one view of every SCCA in flight, for BCM Admin",
    ),
    "bianca.access": ("bianca", "See the BIA menu and open the BIAs you take part in"),
    "bianca.config.view": ("bianca", "Read BIA parameter and approval-template versions"),
    "bianca.config.manage": ("bianca", "Edit draft BIA configurations and request publication"),
    "bianca.config.publish": ("bianca", "Approve another person's BIA configuration publication"),
    "bianca.create": ("bianca", "Create a new BIA (on the web or by uploading the Excel template)"),
    "bianca.view_all": ("bianca", "Open and list every BIA"),
    "bianca.report.download": ("bianca", "Download the Excel and PDF of a BIA"),
    "bianca.monitor": (
        "bianca",
        "See BIA Monitoring: KPIs, the register of BIAs, bottlenecks and exports",
    ),
    "bianca.approval.manage": (
        "bianca",
        "Use the BCM approval board: nudge, reassign a step, approve on behalf",
    ),
    "bianca.window.exception": (
        "bianca",
        "Open one Group for one reason outside the BIA assessment windows (window exceptions)",
    ),
    "bianca.control_center.view": (
        "bianca",
        "Open the BCM Control Center: one view of every BIA in flight, for BCM Admin",
    ),
    "bcp.access": ("bcp", "See the BCP menu and open the BCPs of the Groups you coordinate"),
    "bcp.create": (
        "bcp",
        "Create the BCP of a Group you coordinate from its final BIA, and renew it once final",
    ),
    "bcp.manage_all": (
        "bcp",
        "Create and change the draft BCP of any Group, not only the Groups you coordinate",
    ),
    "bcp.view_all": ("bcp", "Open every BCP, read-only"),
    "bcp.monitor": (
        "bcp",
        "BCP Monitoring of one's own directorate (with bcp.view_all: every BCP)",
    ),
    "bcp.remind": (
        "bcp",
        "Send BCP reminders from Monitoring: to the signer waiting, and renewals due",
    ),
    "bcp.approval.manage": (
        "bcp",
        "Manage BCP approval on the board (reassign steps and approve on behalf)",
    ),
    "bcp.reminders.manage": (
        "bcp",
        "Change the BCP reminder, escalation and renewal-notice rules, and run them now",
    ),
    "bcp.report.download": ("bcp", "Download the Word and PDF of a BCP"),
    "bcp.config.view": ("bcp", "Read BCP configuration versions"),
    "bcp.config.manage": ("bcp", "Edit draft BCP configurations and request publication"),
    "bcp.config.publish": ("bcp", "Approve another person's BCP configuration publication"),
    "sites.access": (
        "sites",
        "See the Sites menu: the building pages, the building map, the guidebook, disasters and"
        " incidents (read only; adding and editing need RA edit rights)",
    ),
    "sites.master": (
        "sites",
        "See Master data > Building: every building and branch (adding and editing"
        " need RA edit rights)",
    ),
    "masterdata.organization.manage": ("masterdata", "Add units to the organization structure"),
    "masterdata.bcm_roles.view": ("masterdata", "View operational BCM role assignments"),
    "masterdata.bcm_roles.manage": ("masterdata", "Manage operational BCM role assignments"),
    "masterdata.mtd.view": (
        "masterdata",
        "Read Master data > Master MTD, the MTD choices of the BIA",
    ),
    "masterdata.mtd.manage": (
        "masterdata",
        "Add and change the MTD choices of the BIA in Master data > Master MTD (used from the"
        " next BIA configuration version)",
    ),
    "masterdata.business_function.view": (
        "masterdata",
        "Read Master data > Business functions: the business functions put in the BIAs, with"
        " the history of their content",
    ),
    "masterdata.business_function.manage": (
        "masterdata",
        "Rename a business function in Master data > Business functions, or take it off the"
        " lookup of the BIA form",
    ),
    "masterdata.bcp_scenario.view": (
        "masterdata",
        "Read Master data > BCP scenario and procedure",
    ),
    "masterdata.bcp_scenario.manage": (
        "masterdata",
        "Change the BCP scenarios and their standard procedures (used from the next BCP"
        " configuration version)",
    ),
    "masterdata.access": (
        "masterdata",
        "See Administration > Master data, the page that lists the masters (each master keeps"
        " its own permission)",
    ),
    "ra.access": (
        "ra",
        "RA (head office): see its menus; open its assessments and its buildings; sign off when"
        " assigned",
    ),
    "ra.edit": (
        "ra",
        "RA (head office): create and edit buildings and assessments; delete what you created",
    ),
    "ra.manage": (
        "ra",
        "RA (head office): delete any building or assessment, change a signer, approve on a"
        " signer's behalf, return or reopen an RA; edit the disaster and incident guidebooks",
    ),
    "ra_branch.access": (
        "ra",
        "RA Branch: see its menus; open its assessments and its branches; sign off when assigned",
    ),
    "ra_branch.edit": (
        "ra",
        "RA Branch: create and edit branches and assessments; delete what you created",
    ),
    "ra_branch.manage": (
        "ra",
        "RA Branch: delete any branch or assessment, change a signer, approve on a signer's"
        " behalf, return or reopen an RA; edit the disaster and incident guidebooks",
    ),
    "ra.monitor": (
        "ra",
        "RA (head office): see every RA in Monitoring and work on any building's annual review"
        " (without it, Monitoring shows the RAs you take part in and your access scope)",
    ),
    "ra_branch.monitor": (
        "ra",
        "RA Branch: see every RA in Monitoring and work on any branch's annual review (without"
        " it, Monitoring shows the RAs you take part in and your access scope)",
    ),
    "sites.disaster.declare": ("sites", "Declare disasters"),
    "sites.disaster.update": ("sites", "Update, close and reopen disasters"),
    "sites.incident.declare": ("sites", "Declare incidents"),
    "sites.incident.update": ("sites", "Update, close and reopen incidents"),
    "sites.approve": (
        "sites",
        "Approve or reject new buildings, building deactivations and declared disasters and"
        " incidents"
        " requested by someone else",
    ),
    "sites.config.view": (
        "sites",
        "Read the Sites configuration: disaster or incident per hazard and earthquakes",
    ),
    "sites.config.manage": (
        "sites",
        "Change the Sites configuration: disaster or incident per hazard and earthquakes",
    ),
    "ra.window.exception": (
        "ra",
        "Open one building for one reason outside RA's assessment windows (window exceptions)",
    ),
    "ra_branch.window.exception": (
        "ra",
        "Open one branch for one reason outside RA Branch's assessment windows (window exceptions)",
    ),
    "ra.control_center.view": (
        "ra",
        "Open the RA BCM Control Center: one view of every RA in flight, for BCM Admin",
    ),
    "ra_branch.control_center.view": (
        "ra",
        "Open the RA Branch BCM Control Center: one view of every RA Branch in flight, for BCM "
        "Admin",
    ),
    "ra.migrate": (
        "ra",
        "Bring signed RA and RA Branch workbooks into BCM Tools (Administration > RA migration)",
    ),
    "ra.config.view": (
        "ra",
        "Read the RA configuration: hazards, guides, sign-off roles, texts, divisions, team"
        " diagrams, assessment windows, reminders, access scope, past disasters, emergency places",
    ),
    "ra.config.manage": (
        "ra",
        "Edit the draft RA configuration version (with its divisions, team diagrams and"
        " assessment windows), the reminders, the access scope, the past disasters and the"
        " emergency places; request the publish",
    ),
    "ra.config.publish": (
        "ra",
        "Approve the publish of an RA configuration version requested by someone else",
    ),
    "admin.users.manage": ("admin", "Create, edit, deactivate and unlock users"),
    "admin.roles.manage": ("admin", "Create roles and grant permissions"),
    "admin.menus.manage": ("admin", "Edit, reorder and hide menu items"),
    "admin.settings.mail": ("admin", "Edit the SMTP settings and send a test email"),
    "admin.audit.view": ("admin", "Read the sign-in, admin and email logs"),
}

ADMINISTRATOR = "administrator"
# RA permissions of the default roles (the Administrator holds every permission). The
# migration that adds RA to an existing database grants the same. Every default role also sees
# the Sites menu (sites.access).
# RA (head office) and RA Branch are granted separately (ra.* and ra_branch.*); these roles
# hold both sides.
RA_GRANTS: dict[str, tuple[str, ...]] = {
    "bcm_admin": (
        "sites.access",
        "sites.master",
        "ra.access",
        "ra.edit",
        "ra.manage",
        "ra_branch.access",
        "ra_branch.edit",
        "ra_branch.manage",
        "ra.monitor",
        "ra_branch.monitor",
        "sites.disaster.declare",
        "sites.disaster.update",
        "sites.incident.declare",
        "sites.incident.update",
        "sites.approve",
        "sites.config.view",
        "sites.config.manage",
        "ra.config.view",
        "ra.config.manage",
        "ra.config.publish",
        "ra.window.exception",
        "ra_branch.window.exception",
        "ra.control_center.view",
        "ra_branch.control_center.view",
        "ra.migrate",
    ),
    "bcm_management": (
        "sites.access",
        "ra.access",
        "ra_branch.access",
        "ra.monitor",
        "ra_branch.monitor",
        "sites.disaster.declare",
        "sites.disaster.update",
        "sites.incident.declare",
        "sites.incident.update",
        "sites.approve",
        "sites.config.view",
        "ra.config.view",
    ),
    # Users who work on RAs may declare disasters and incidents (someone else approves them);
    # updating and closing them is BCM's.
    "bcm_user": (
        "sites.access",
        "ra.access",
        "ra.edit",
        "ra_branch.access",
        "ra_branch.edit",
        "sites.disaster.declare",
        "sites.incident.declare",
    ),
    "viewer": ("sites.access", "ra.access", "ra_branch.access"),
    # One side only.
    "ra_hq_user": (
        "sites.access",
        "ra.access",
        "ra.edit",
        "sites.disaster.declare",
        "sites.incident.declare",
    ),
    "ra_branch_user": (
        "sites.access",
        "ra_branch.access",
        "ra_branch.edit",
        "sites.disaster.declare",
        "sites.incident.declare",
    ),
}

# BIANCA permissions of the default roles (the Administrator holds every permission). The
# migration that adds BIANCA to an existing database grants the same.
BIANCA_GRANTS: dict[str, tuple[str, ...]] = {
    "bcm_admin": (
        "bianca.access",
        "bianca.create",
        "bianca.view_all",
        "bianca.report.download",
        "bianca.monitor",
        "bianca.approval.manage",
        "bianca.window.exception",
        "bianca.control_center.view",
    ),
    "bcm_management": (
        "bianca.access",
        "bianca.view_all",
        "bianca.report.download",
        "bianca.monitor",
    ),
    "bcm_user": ("bianca.access", "bianca.create", "bianca.report.download"),
    "viewer": ("bianca.access",),
}

# BCP permissions of the default roles (the Administrator holds every permission). BCM admins
# create and change any Group's BCP, beside its BCM coordinator (decision 5 Dec 2026, replacing
# D39's "BCM Admin only reads"); BCM management reads every BCP. The migrations that add BCP
# Manage and bcp.manage_all grant the same to existing databases.
BCP_GRANTS: dict[str, tuple[str, ...]] = {
    "bcm_admin": (
        "bcp.access",
        "bcp.manage_all",
        "bcp.view_all",
        "bcp.approval.manage",
        "bcp.report.download",
        "bcp.monitor",
        "bcp.remind",
        "bcp.reminders.manage",
    ),
    "bcm_management": (
        "bcp.access",
        "bcp.view_all",
        "bcp.approval.manage",
        "bcp.report.download",
        "bcp.monitor",
    ),
    "bcm_user": ("bcp.access", "bcp.create", "bcp.report.download"),
    "viewer": ("bcp.access",),
}

# Master data (Administration > Master data). The migration that adds it gives
# masterdata.access to every role holding sites.master or bianca.config.view.
MASTERDATA_GRANTS: dict[str, tuple[str, ...]] = {
    # The BCM team keeps the organization structure with the administrators (2026-11-24).
    "bcm_admin": (
        "masterdata.access",
        "masterdata.organization.manage",
        # Master business function (MoM 10 Dec): the BCM team keeps it.
        "masterdata.business_function.view",
        "masterdata.business_function.manage",
    ),
}

DEFAULT_ROLES: dict[str, tuple[str, str, tuple[str, ...], bool]] = {
    ADMINISTRATOR: (
        "Administrator",
        "Full access, including Administration.",
        tuple(PERMISSIONS),
        True,
    ),
    "bcm_admin": (
        "BCM Admin",
        "Works on every SCCA and RA: monitoring, the approval board, the settings, disasters,"
        " incidents and their guidebooks.",
        (
            "scca.access",
            "scca.create",
            "scca.view_all",
            "scca.report.download",
            "scca.monitor",
            "scca.approval.manage",
            "scca.settings.manage",
            "scca.config.view",
            "scca.config.manage",
            "scca.config.publish",
            "scca.application.view",
            "scca.application.manage",
            "scca.migrate",
            "scca.window.exception",
            "scca.control_center.view",
            *RA_GRANTS["bcm_admin"],
            *BIANCA_GRANTS["bcm_admin"],
            *BCP_GRANTS["bcm_admin"],
            *MASTERDATA_GRANTS["bcm_admin"],
        ),
        False,
    ),
    "bcm_management": (
        "BCM Management",
        "Watches every SCCA in Monitoring and opens SCCAs and RAs read-only; declares and closes"
        " disasters.",
        (
            "scca.access",
            "scca.view_all",
            "scca.report.download",
            "scca.monitor",
            "scca.config.view",
            "scca.application.view",
            *RA_GRANTS["bcm_management"],
            *BIANCA_GRANTS["bcm_management"],
            *BCP_GRANTS["bcm_management"],
        ),
        False,
    ),
    "bcm_user": (
        "BCM User",
        "Creates SCCAs and RAs and works on the ones they take part in.",
        (
            "scca.access",
            "scca.create",
            "scca.report.download",
            *RA_GRANTS["bcm_user"],
            *BIANCA_GRANTS["bcm_user"],
            *BCP_GRANTS["bcm_user"],
        ),
        False,
    ),
    "viewer": (
        "Viewer",
        "Opens the SCCAs and RAs they sign off; cannot create.",
        ("scca.access", *RA_GRANTS["viewer"], *BIANCA_GRANTS["viewer"], *BCP_GRANTS["viewer"]),
        False,
    ),
    "ra_hq_user": (
        "RA HQ User",
        "Creates and works on head office RAs and buildings only (RA, not RA Branch).",
        RA_GRANTS["ra_hq_user"],
        False,
    ),
    "ra_branch_user": (
        "RA Branch User",
        "Creates and works on branch RAs and branches only (RA Branch, not RA).",
        RA_GRANTS["ra_branch_user"],
        False,
    ),
}

# code, label, icon, route, parent code, order, permission
DEFAULT_MENUS: tuple[tuple[str, str, str, str | None, str | None, int, str | None], ...] = (
    ("home", "Home", "i-lucide-house", "/", None, 10, None),
    ("scca", "SCCA", "i-lucide-shield-check", None, None, 20, None),
    (
        "scca.monitoring",
        "Monitoring",
        "i-lucide-chart-column",
        "/scca/monitoring",
        "scca",
        10,
        "scca.access",
    ),
    ("scca.manage", "Manage", "i-lucide-list-checks", "/scca/manage", "scca", 20, "scca.access"),
    (
        "scca.approval",
        "Approval",
        "i-lucide-badge-check",
        "/scca/approval",
        "scca",
        30,
        "scca.access",
    ),
    # The BCM board and the window exceptions are tabs of the BCM Control Center (PRD
    # 10 Dec 2026); SCCA > Window exceptions is a retired menu.
    (
        "scca.control_center",
        "BCM Control Center",
        "i-lucide-layout-dashboard",
        "/scca/control-center",
        "scca",
        40,
        "scca.control_center.view",
    ),
    ("bianca", "BIA", "i-lucide-file-spreadsheet", None, None, 25, None),
    # BCP: the Group's business continuity plan, made from its final BIA.
    ("bcp", "BCP", "i-lucide-life-buoy", None, None, 27, None),
    (
        "bcp.monitoring",
        "Monitoring",
        "i-lucide-chart-column",
        "/bcp/monitoring",
        "bcp",
        10,
        "bcp.access",
    ),
    ("bcp.manage", "Manage", "i-lucide-list-checks", "/bcp/manage", "bcp", 20, "bcp.access"),
    (
        "bcp.approval",
        "Approval",
        "i-lucide-badge-check",
        "/bcp/approval",
        "bcp",
        30,
        "bcp.access",
    ),
    (
        "bianca.monitoring",
        "Monitoring",
        "i-lucide-chart-column",
        "/bianca/monitoring",
        "bianca",
        10,
        "bianca.monitor",
    ),
    (
        "bianca.manage",
        "Manage",
        "i-lucide-list-checks",
        "/bianca/manage",
        "bianca",
        20,
        "bianca.access",
    ),
    (
        "bianca.approval",
        "Approval",
        "i-lucide-badge-check",
        "/bianca/approval",
        "bianca",
        30,
        "bianca.access",
    ),
    # The BCM board and the window exceptions are tabs of the BCM Control Center (MoM 14 Dec),
    # as SCCA's and RA's; BIA > Window exceptions is a retired menu.
    (
        "bianca.control_center",
        "BCM Control Center",
        "i-lucide-layout-dashboard",
        "/bianca/control-center",
        "bianca",
        40,
        "bianca.control_center.view",
    ),
    ("ra", "RA HO", "i-lucide-building-2", None, None, 30, None),
    (
        "ra.monitoring",
        "Monitoring",
        "i-lucide-chart-column",
        "/ra/monitoring",
        "ra",
        10,
        "ra.access",
    ),
    ("ra.manage", "Manage", "i-lucide-list-checks", "/ra/manage", "ra", 20, "ra.access"),
    ("ra.approval", "Approval", "i-lucide-badge-check", "/ra/approval", "ra", 30, "ra.access"),
    # The BCM board and the window exceptions are tabs of the BCM Control Center, as SCCA's;
    # RA HO > Window exceptions and RA Branch > Window exceptions are retired menus.
    (
        "ra.control_center",
        "BCM Control Center",
        "i-lucide-layout-dashboard",
        "/ra/control-center",
        "ra",
        40,
        "ra.control_center.view",
    ),
    ("ra_branch", "RA Branch", "i-lucide-landmark", None, None, 40, None),
    (
        "ra_branch.monitoring",
        "Monitoring",
        "i-lucide-chart-column",
        "/ra-branch/monitoring",
        "ra_branch",
        10,
        "ra_branch.access",
    ),
    (
        "ra_branch.manage",
        "Manage",
        "i-lucide-list-checks",
        "/ra-branch/manage",
        "ra_branch",
        20,
        "ra_branch.access",
    ),
    (
        "ra_branch.approval",
        "Approval",
        "i-lucide-badge-check",
        "/ra-branch/approval",
        "ra_branch",
        30,
        "ra_branch.access",
    ),
    (
        "ra_branch.control_center",
        "BCM Control Center",
        "i-lucide-layout-dashboard",
        "/ra-branch/control-center",
        "ra_branch",
        40,
        "ra_branch.control_center.view",
    ),
    # Sites: the building map, shared by RA and RA Branch, and the events by their hazard's type
    # (Administration > Sites configuration > Disaster or incident): Disaster and Incident, each
    # with Monitoring, Manage, Approval and the Guidebook of its hazards. Its own permission
    # (sites.access) opens them, whoever holds it. A building's page opens from its RA and
    # from Administration > Master building.
    ("locations", "Sites", "i-lucide-map-pinned", None, None, 50, None),
    (
        "locations.map",
        "Building map",
        "i-lucide-map",
        "/sites/map",
        "locations",
        20,
        "sites.access",
    ),
    ("disaster", "Disaster", "i-lucide-siren", None, "locations", 50, None),
    (
        "disaster.monitoring",
        "Monitoring",
        "i-lucide-chart-column",
        "/disasters/monitoring",
        "disaster",
        10,
        "sites.access",
    ),
    (
        "disaster.manage",
        "Manage",
        "i-lucide-list-checks",
        "/disasters",
        "disaster",
        20,
        "sites.access",
    ),
    (
        "disaster.approval",
        "Approval",
        "i-lucide-badge-check",
        "/disasters/approval",
        "disaster",
        30,
        "sites.access",
    ),
    (
        "disaster.guidebook",
        "Guidebook",
        "i-lucide-book-marked",
        "/disasters/guidebook",
        "disaster",
        40,
        "sites.access",
    ),
    ("incident", "Incident", "i-lucide-triangle-alert", None, "locations", 60, None),
    (
        "incident.monitoring",
        "Monitoring",
        "i-lucide-chart-column",
        "/incidents/monitoring",
        "incident",
        10,
        "sites.access",
    ),
    (
        "incident.manage",
        "Manage",
        "i-lucide-list-checks",
        "/incidents",
        "incident",
        20,
        "sites.access",
    ),
    (
        "incident.approval",
        "Approval",
        "i-lucide-badge-check",
        "/incidents/approval",
        "incident",
        30,
        "sites.access",
    ),
    (
        "incident.guidebook",
        "Guidebook",
        "i-lucide-book-marked",
        "/incidents/guidebook",
        "incident",
        40,
        "sites.access",
    ),
    # What waits for someone, across every module (services/tasks.py): everyone's own tasks,
    # and for BCM everything waiting, stuck or overdue. Shown with SCCA, RA or RA Branch access
    # (SHARED_MENU_GROUPS).
    ("tasks", "Task Management", "i-lucide-list-todo", "/tasks", None, 60, "scca.access"),
    ("admin", "Administration", "i-lucide-settings", None, None, 90, None),
    # A group: one submenu per tab of the page (the tab in the query), so the sections open from
    # the sidebar and keep one draft between them. Like every menu, an administrator can reorder,
    # move or hide them in Administration > Menus; the page's tabs follow the submenu order.
    ("admin.bianca-config", "BIA configuration", "i-lucide-file-cog", None, "admin", 55, None),
    *(
        (
            f"bianca_config.{tab}",
            label,
            icon,
            f"/admin/bianca-config?tab={tab}",
            "admin.bianca-config",
            order,
            permission,
        )
        for order, (tab, label, icon, permission) in enumerate(
            (
                ("versions", "Versions", "i-lucide-git-branch", "bianca.config.view"),
                ("personnel", "Personnel levels", "i-lucide-users", "bianca.config.view"),
                ("lists", "Lists", "i-lucide-list", "bianca.config.view"),
                ("impact", "Impact and MTD", "i-lucide-calculator", "bianca.config.view"),
                ("locations", "Office location types", "i-lucide-map-pin", "bianca.config.view"),
                ("guides", "Guides and statements", "i-lucide-list-checks", "bianca.config.view"),
                ("steps", "Approval template", "i-lucide-signature", "bianca.config.view"),
                (
                    "windows",
                    "Assessment windows",
                    "i-lucide-calendar-range",
                    "bianca.config.view",
                ),
                (
                    "reminders",
                    "Reminders and escalation",
                    "i-lucide-bell-ring",
                    "bianca.approval.manage",
                ),
                (
                    "email-templates",
                    "Email templates",
                    "i-lucide-mails",
                    "bianca.config.view",
                ),
                ("changes", "Changes", "i-lucide-git-compare", "bianca.config.view"),
            ),
            start=1,
        )
    ),
    # BCP configuration: the same layout as BIA configuration, one submenu per tab.
    ("admin.bcp-config", "BCP configuration", "i-lucide-file-cog", None, "admin", 56, None),
    *(
        (
            f"bcp_config.{tab}",
            label,
            icon,
            f"/admin/bcp-config?tab={tab}",
            "admin.bcp-config",
            order,
            permission,
        )
        for order, (tab, label, icon, permission) in enumerate(
            (
                ("versions", "Versions", "i-lucide-git-branch", "bcp.config.view"),
                ("scope", "Scope and triggers", "i-lucide-target", "bcp.config.view"),
                ("text", "Standard text", "i-lucide-file-text", "bcp.config.view"),
                ("glossary", "Glossary", "i-lucide-book-open", "bcp.config.view"),
                ("teams", "Crisis teams", "i-lucide-users", "bcp.config.view"),
                ("lod", "Level of disruption", "i-lucide-siren", "bcp.config.view"),
                ("workaround", "Workaround conditions", "i-lucide-route", "bcp.config.view"),
                ("contacts", "Contacts and checklists", "i-lucide-contact", "bcp.config.view"),
                ("steps", "Approval template", "i-lucide-signature", "bcp.config.view"),
                ("rules", "Document rules", "i-lucide-settings-2", "bcp.config.view"),
                (
                    "reminders",
                    "Reminders and escalation",
                    "i-lucide-bell-ring",
                    "bcp.reminders.manage",
                ),
                (
                    "email-templates",
                    "Email templates",
                    "i-lucide-mails",
                    "bcp.config.view",
                ),
                ("changes", "Changes", "i-lucide-git-compare", "bcp.config.view"),
            ),
            start=1,
        )
    ),
    ("admin.users", "Users", "i-lucide-users", "/admin/users", "admin", 10, "admin.users.manage"),
    (
        "admin.roles",
        "Roles and permissions",
        "i-lucide-key-round",
        "/admin/roles",
        "admin",
        20,
        "admin.roles.manage",
    ),
    (
        "admin.menus",
        "Menus",
        "i-lucide-panel-left",
        "/admin/menus",
        "admin",
        30,
        "admin.menus.manage",
    ),
    (
        "admin.mail",
        "Email settings",
        "i-lucide-mail",
        "/admin/settings/email",
        "admin",
        40,
        "admin.settings.mail",
    ),
    (
        "admin.audit",
        "Audit log",
        "i-lucide-scroll-text",
        "/admin/audit",
        "admin",
        50,
        "admin.audit.view",
    ),
    # Organization structure: LDAP data with HR's corrections, no longer a Master data entry
    # (2026-12-02). Same permission as before, so who read it there still does.
    (
        "admin.organization",
        "Organization structure",
        "i-lucide-network",
        "/admin/organization",
        "admin",
        44,
        "masterdata.access",
    ),
    ("admin.masterdata", "Master data", "i-lucide-database", None, "admin", 45, None),
    (
        "masterdata.bcm_roles",
        "Mapping BCM Roles",
        "i-lucide-users",
        "/masterdata/bcm-roles",
        "admin.masterdata",
        25,
        "masterdata.bcm_roles.view",
    ),
    (
        "masterdata.building",
        "Master building",
        "i-lucide-building",
        "/masterdata/masterbuilding",
        "admin.masterdata",
        30,
        "sites.master",
    ),
    # Every disaster record BCM Tools keeps, one source per tab (2026-12-15).
    (
        "masterdata.historical_data",
        "Historical data",
        "i-lucide-history",
        "/masterdata/historical-data",
        "admin.masterdata",
        31,
        "ra.config.view",
    ),
    (
        "masterdata.mtd",
        "Master MTD",
        "i-lucide-timer",
        "/masterdata/mtd",
        "admin.masterdata",
        35,
        "masterdata.mtd.view",
    ),
    (
        "masterdata.business_function",
        "Business functions",
        "i-lucide-briefcase-business",
        "/masterdata/business-functions",
        "admin.masterdata",
        37,
        "masterdata.business_function.view",
    ),
    (
        "masterdata.bcp_scenario",
        "BCP scenario and procedure",
        "i-lucide-route",
        "/masterdata/bcp-scenarios",
        "admin.masterdata",
        40,
        "masterdata.bcp_scenario.view",
    ),
    (
        "admin.applications",
        "Applications",
        "i-lucide-app-window",
        "/admin/applications",
        "admin",
        46,
        "scca.application.view",
    ),
    (
        "admin.scca_config",
        "SCCA configuration",
        "i-lucide-file-cog",
        "/admin/scca-config",
        "admin",
        47,
        "scca.config.view",
    ),
    (
        "admin.scca_migration",
        "SCCA migration",
        "i-lucide-file-up",
        "/admin/scca-migration",
        "admin",
        48,
        "scca.migrate",
    ),
    (
        "admin.ra_config",
        "RA configuration",
        "i-lucide-file-cog",
        "/admin/ra-config",
        "admin",
        48,
        "ra.config.view",
    ),
    (
        "admin.ra_migration",
        "RA migration",
        "i-lucide-file-up",
        "/admin/ra-migration",
        "admin",
        48,
        "ra.migrate",
    ),
    # Disaster or incident per hazard, the earthquakes and the past disasters (DIBI, WHO,
    # OpenAQ, BMKG weather warnings): live settings of the Sites menu, not versioned.
    (
        "admin.sites_config",
        "Sites configuration",
        "i-lucide-map-pinned",
        "/admin/sites-config",
        "admin",
        49,
        "sites.config.view",
    ),
)


def permission_codes(user: User | None) -> list[str]:
    if user is None or not user.is_active:
        return []
    return sorted({perm.code for role in user.roles for perm in role.permissions})


def has(permissions: list[str] | set[str], *codes: str) -> bool:
    """True if the user holds any of `codes`."""
    return any(code in permissions for code in codes)


def bump(user_ids: list[int] | None = None) -> None:
    """Make the given users (all when None) reload their permissions on the next request."""
    query = db.update(User).values(permissions_version=User.permissions_version + 1)
    if user_ids is not None:
        if not user_ids:
            return
        query = query.where(User.id.in_(user_ids))
    db.session.execute(query)


def set_user_roles(user: User, role_ids: list[int], actor: User | None) -> None:
    roles = db.session.scalars(db.select(Role).where(Role.id.in_(role_ids))).all()
    if len(roles) != len(set(role_ids)):
        from ...errors import ValidationFailed

        raise ValidationFailed({"role_ids": "Unknown role."})
    db.session.execute(db.delete(UserRole).where(UserRole.user_id == user.id))
    for role in roles:
        db.session.add(
            UserRole(user_id=user.id, role_id=role.id, assigned_by_id=actor.id if actor else None)
        )
    db.session.flush()
    db.session.expire(user, ["roles"])
    bump([user.id])


def users_with(code: str):
    """A subquery of the ids of active users holding permission `code`."""
    from ...models import role_permissions

    return (
        db.select(UserRole.user_id)
        .join(role_permissions, role_permissions.c.role_id == UserRole.role_id)
        .join(Permission, Permission.id == role_permissions.c.permission_id)
        .where(Permission.code == code)
    )


@dataclass
class MenuNode:
    menu: Menu
    children: list[MenuNode]

    def as_dict(self) -> dict:
        return {
            "id": self.menu.id,
            "code": self.menu.code,
            "label": self.menu.label,
            "icon": self.menu.icon,
            "route": self.menu.route,
            "children": [child.as_dict() for child in self.children],
        }


# Menus that are gone. `sync` deletes them, so an older build that shares the database and adds
# them back (its own DEFAULT_MENUS) doesn't keep them: Location > Disasters (d1f6b3a8e5c2) and
# Location > Buildings (e4b8d2f6a1c3), Sites > Guidebook (d9b2f5a7c3e1),
# Administration > Master building (e7d1b4f9a6c2), now under Master data, and the Master data
# entries other than Mapping BCM Roles, Master building and Master MTD:
# the Overview page and the shortcuts to Applications and the BIA configuration (each has its
# own menu under Administration). Master MTD (masterdata.mtd) is a master of its own, not one
# of those shortcuts. Master data > Organization structure (masterdata.structure) is now
# Administration > Organization structure (admin.organization, 2026-12-02). SCCA > Window
# exceptions (scca.window_exceptions) is a tab of SCCA > BCM Control Center (2026-12-10), and
# RA HO and RA Branch > Window exceptions of their BCM Control Centers (2026-12-11).
RETIRED_MENUS = (
    "locations.crises",
    "locations.register",
    "locations.guidebook",
    "admin.buildings",
    "masterdata.overview",
    "masterdata.apps",
    "masterdata.config",
    "masterdata.expected",
    "masterdata.frequency",
    "masterdata.guides",
    "masterdata.alternate",
    "masterdata.risk",
    "masterdata.usage",
    "masterdata.capacity",
    "masterdata.structure",
    "scca.window_exceptions",
    "ra.window_exceptions",
    "ra_branch.window_exceptions",
)
# Groups that sit under another group (code -> parent). `sync` moves them back there when they
# are found at the top level (e.g. added by an older build); a move inside the group is kept.
NESTED_MENUS = {"disaster": "locations", "incident": "locations"}

# Under these top-level groups a menu's permission also opens with the ones listed. (The
# Sites menus have their own permission, sites.access.)
SHARED_MENU_GROUPS: dict[str, dict[str, tuple[str, ...]]] = {
    # Task Management spans every module: any module's access opens it.
    "admin": {
        "masterdata.access": ("masterdata.organization.manage",),
        "masterdata.bcm_roles.view": ("masterdata.bcm_roles.manage",),
        "masterdata.mtd.view": ("masterdata.mtd.manage",),
        "masterdata.business_function.view": ("masterdata.business_function.manage",),
        "masterdata.bcp_scenario.view": ("masterdata.bcp_scenario.manage",),
        "scca.application.view": ("scca.application.manage",),
    },
    "tasks": {"scca.access": ("ra.access", "ra_branch.access", "bianca.access")},
}

# Individual submenu items reachable by operational/reminder admins without granting the whole
# configuration version section (e.g. bcm_admin editing BCP Email templates beside Reminders).
SHARED_MENUS: dict[str, tuple[str, ...]] = {
    "bcp_config.email-templates": ("bcp.reminders.manage", "bcp.approval.manage"),
}


def menu_tree(permissions: list[str] | None) -> list[MenuNode]:
    """Active menus visible with `permissions` (all menus when None), as a tree. A group with
    no route shows only when one of its children does."""
    rows = db.session.scalars(
        db.select(Menu).where(Menu.is_active.is_(True)).order_by(Menu.sort_order, Menu.id)
    ).all()

    def visible(menu: Menu, group: str | None) -> bool:
        if permissions is None or menu.permission is None:
            return True
        code = menu.permission.code
        also = (
            *SHARED_MENU_GROUPS.get(group or menu.code, {}).get(code, ()),
            *SHARED_MENUS.get(menu.code, ()),
        )
        return any(c in permissions for c in (code, *also))

    def build(parent_id: int | None, group: str | None = None) -> list[MenuNode]:
        nodes = []
        for menu in rows:
            if menu.parent_id != parent_id or not visible(menu, group):
                continue
            node = MenuNode(menu, build(menu.id, group or menu.code))
            if menu.route is None and not node.children:
                continue
            nodes.append(node)
        return nodes

    return build(None)


def sync() -> dict[str, int]:
    """Add missing permissions, default roles and menus, delete the retired menus and put the
    nested groups back under their group. Keeps admin edits; the Administrator role always holds
    every permission."""
    added = {"permissions": 0, "roles": 0, "menus": 0}
    by_code = {p.code: p for p in db.session.scalars(db.select(Permission))}
    for code, (module, description) in PERMISSIONS.items():
        perm = by_code.get(code)
        if perm is None:
            perm = Permission(code=code, module=module, description=description)
            db.session.add(perm)
            by_code[code] = perm
            added["permissions"] += 1
        else:
            perm.module, perm.description = module, description
    db.session.flush()

    roles = {r.code: r for r in db.session.scalars(db.select(Role))}
    for code, (name, description, codes, system) in DEFAULT_ROLES.items():
        if code in roles:
            continue
        role = Role(code=code, name=name, description=description, is_system=system)
        role.permissions = [by_code[c] for c in codes]
        db.session.add(role)
        roles[code] = role
        added["roles"] += 1
    admin = roles[ADMINISTRATOR]
    admin.is_system = True
    missing = [p for p in by_code.values() if p not in admin.permissions]
    if missing:
        admin.permissions = [*admin.permissions, *missing]
        bump()
    db.session.flush()

    menus = {m.code: m for m in db.session.scalars(db.select(Menu))}
    for code in RETIRED_MENUS:
        if code in menus:
            db.session.delete(menus.pop(code))
    orders = {code: order for code, _l, _i, _r, _p, order, _perm in DEFAULT_MENUS}
    for code, parent in NESTED_MENUS.items():
        menu, group = menus.get(code), menus.get(parent)
        if menu is not None and group is not None and menu.parent_id is None:
            menu.parent_id, menu.sort_order = group.id, orders[code]
    db.session.flush()
    for code, label, icon, route, parent, order, perm in DEFAULT_MENUS:
        if code in menus:
            continue
        menu = Menu(
            code=code,
            label=label,
            icon=icon,
            route=route,
            parent_id=menus[parent].id if parent else None,
            sort_order=order,
            permission=by_code[perm] if perm else None,
        )
        db.session.add(menu)
        db.session.flush()
        menus[code] = menu
        added["menus"] += 1
    db.session.commit()
    return added
