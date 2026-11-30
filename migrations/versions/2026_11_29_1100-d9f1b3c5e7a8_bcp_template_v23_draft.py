"""BCP configuration: a draft closer to template ver.23 (Rencana 4b, D68)

V1 is published and never changes (D11), so the template's condition fields and options come as
a draft made from the active version, which BCM completes and two people publish:

- Kondisi 1: the "Proses bisnis" field (optional; one critical function may run several
  processes).
- Kondisi 2: Skenario 1 (A down, B down) and Skenario 2 (A down, B up) per business critical
  function, Skenario lainnya (optional), and the explanation of an RTO longer than the MTD (only
  for those functions, D58).
- Kondisi 5: the question whether the unit runs one of the 4 priority transactions, with the
  template's reference to the Bankwide BCP for Cyber Attack.
- Approval template: the BCM Head step takes a user with an active BCM Head assignment (D73);
  every fixed step waits for BCM to pick its user (D71), which the draft's problems list.

If a draft exists, what it lacks is added to it (nothing it has is changed) and its publication
request is withdrawn. Running it again changes nothing. Self-contained: it does not import the
application, whose code changes after this migration.

Revision ID: d9f1b3c5e7a8
Revises: c7e9a1b3d5f6
Create Date: 2026-11-29 11:00:00
"""

from copy import deepcopy

import sqlalchemy as sa
from alembic import op

revision = "d9f1b3c5e7a8"
down_revision = "c7e9a1b3d5f6"
branch_labels = None
depends_on = None

COLUMNS = {
    "k1_main_site": [
        {
            "code": "business_process",
            "label": "Proses bisnis",
            "example": "Isikan dengan proses bisnis/proses kerja jika 1 fungsi kritikal memiliki"
            " beberapa proses",
            "active": True,
            "required_for": "none",
        }
    ],
    "k2_system_network": [
        {
            "code": "scenario_1",
            "label": "Skenario 1 · Gangguan bankwide (A↓B↓)",
            "example": "Proses manual dengan bank koresponden",
            "active": True,
            "required_for": "critical",
        },
        {
            "code": "scenario_2",
            "label": "Skenario 2 · Gangguan bankwide (A↓B↑)",
            "example": "Transaksi melalui other system (B) yang masih berjalan",
            "active": True,
            "required_for": "critical",
        },
        {
            "code": "scenario_other",
            "label": "Skenario lainnya (gangguan lokal, komunikasi, dll.)",
            "example": "Skenario aplikasi tertentu down: input manual sesuai prosedur",
            "active": True,
            "required_for": "none",
        },
        {
            "code": "rto_gap",
            "label": "Penjelasan gap RTO > MTD",
            "example": "Range RTO 2-6 jam masih mencakup MTD 4 jam; workaround selama sistem"
            " dipulihkan",
            "active": True,
            "required_for": "rto_over_mtd",
        },
    ],
}
PRIORITY = {
    "k5_cyber": {
        "label": "Unit kerja menjalankan salah satu dari 4 transaksi priority",
        "text": "Untuk workaround skenario gangguan siber yang berdampak Bankwide ini merujuk pada"
        " dokumen B.04.07.P.07 Bankwide Business Continuity Plan (BCP) For Cyber Attack.",
    }
}
ROLES = {"bcm_head": "bcm_head"}
NOTE = (
    "Template ver.23: Proses bisnis (Kondisi 1), Skenario 1/2/lainnya dan penjelasan RTO > MTD"
    " (Kondisi 2), unit 4 transaksi priority (Kondisi 5), penandatangan tetap sebagai user."
)


def template_update(payload: dict) -> dict:
    """Add what template ver.23 has and the payload lacks; keep everything it has."""
    payload = deepcopy(payload)
    for condition in payload["workaround"]["conditions"]:
        have = {column["code"] for column in condition.get("columns", [])}
        for column in COLUMNS.get(condition["code"], []):
            if column["code"] not in have and len(condition["columns"]) < 8:
                condition["columns"].append(dict(column))
        option = PRIORITY.get(condition["code"])
        if option and not condition.get("priority_option"):
            condition["priority_option"] = dict(option)
    for step in payload["approval_steps"]:
        role = ROLES.get(step["code"])
        if role and step["signer_mode"] != "plan_role" and not step.get("bcm_role"):
            step["bcm_role"] = role
    return payload


VERSIONS = sa.table(
    "bcp_config_versions",
    sa.column("id", sa.Integer()),
    sa.column("code", sa.String()),
    sa.column("name", sa.String()),
    sa.column("notes", sa.Text()),
    sa.column("status", sa.String()),
    sa.column("slot", sa.String()),
    sa.column("revision", sa.Integer()),
    sa.column("payload", sa.JSON()),
    sa.column("based_on_id", sa.Integer()),
    sa.column("requested_by_id", sa.Integer()),
    sa.column("requested_at", sa.DateTime()),
)


def apply_to(bind) -> None:
    rows = bind.execute(
        sa.select(
            VERSIONS.c.id,
            VERSIONS.c.code,
            VERSIONS.c.slot,
            VERSIONS.c.revision,
            VERSIONS.c.payload,
            VERSIONS.c.notes,
        )
    ).all()
    draft = next((row for row in rows if row.slot == "draft"), None)
    if draft is not None:
        updated = template_update(draft.payload)
        if updated != draft.payload:
            notes = (
                draft.notes
                if draft.notes and NOTE in draft.notes
                else (f"{draft.notes}\n{NOTE}" if draft.notes else NOTE)
            )
            bind.execute(
                VERSIONS.update()
                .where(VERSIONS.c.id == draft.id)
                .values(
                    payload=updated,
                    revision=draft.revision + 1,
                    notes=notes,
                    requested_by_id=None,
                    requested_at=None,
                )
            )
        return
    active = next((row for row in rows if row.slot == "active"), None)
    if active is None:
        return
    used = {row.code for row in rows}
    number = int(active.code.removeprefix("V")) + 1
    while f"V{number}" in used:
        number += 1
    bind.execute(
        VERSIONS.insert().values(
            code=f"V{number}",
            name=f"BCP configuration V{number} (template ver.23)",
            notes=NOTE,
            status="draft",
            slot="draft",
            revision=1,
            payload=template_update(active.payload),
            based_on_id=active.id,
        )
    )


def upgrade():
    apply_to(op.get_bind())


def downgrade():
    # The draft is BCM's to keep or discard (Administration > BCP configuration).
    pass
