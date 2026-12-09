"""BCP > Manage: the content of the BCP document (Template BCP Unit Kerja ver.23), gathered once
from the BCP and its configuration version, for the Word (`document_docx`) and the PDF
(`document_pdf`) writers (Rencana 6, decided 8 Dec 2026).

Both writers print the same sections in the template's order: the cover and Histori dokumen, the
Proposal for Approval with its sign-off, Bab 1-9 and Lampiran 1-16. What the unit filled in comes
from the BCP; the bank's standard text, glossary, Level of Disruption and default contacts come
from the BCP configuration version the BCP is pinned to. `export` is the download: it records the
audit event and leaves the commit to the route.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from werkzeug.exceptions import Conflict

from ...extensions import db
from ...models import BcpPlan, User
from ..admin import audit
from ..scca.workdays import local, local_today
from . import config, signers

# The Word is the signed document: only a final BCP has one (decided 8 Dec 2026). The PDF is
# also given while the BCP is written or signed, marked DRAFT.
WORD_STATUSES = ("final",)
MIME_TYPES = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
}
UNIT_PLACEHOLDERS = (
    "[Isikan Nama Unit Kerja]",
    "[ISIKAN NAMA UNIT KERJA]",
    "[Nama Unit Kerja]",
    "<< BCP / Group Name >>",
    "<<BCP / Group Name>>",
)
# The image purposes of the template's Lampiran 8, 9, 10 and 15 (services/bcp/images.py).
IMAGE_TITLES = {
    "alt_site_map": "Peta lokasi kerja alternatif",
    "main_site_map": "Peta lokasi kerja utama",
    "alt_layout": "Tata letak ruang lokasi kerja alternatif",
    "assembly_main": "Assembly area lokasi kerja utama",
    "assembly_alt": "Assembly area lokasi kerja alternatif",
    "workaround_flow": "Workflow prosedur workaround",
}
MONTHS = ("Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des")


def id_date(value: date | None) -> str:
    """A date as the template writes it: "01 Jan 2020"."""
    return f"{value.day:02d} {MONTHS[value.month - 1]} {value.year}" if value else ""


@dataclass
class Site:
    building: str = ""
    floor_room: str = ""
    address: str = ""
    phone: str = ""
    ext: str = ""
    fax: str = ""
    work_from_home: bool = False

    @property
    def phone_line(self) -> str:
        """The template's "No Telepon/Fax" value."""
        parts = []
        if self.phone:
            parts.append(f"Telp. {self.phone}" + (f" ext. {self.ext}" if self.ext else ""))
        elif self.ext:
            parts.append(f"ext. {self.ext}")
        if self.fax:
            parts.append(f"Fax. {self.fax}")
        return ", ".join(parts)


@dataclass
class Signer:
    group: str
    title: str
    name: str
    position: str
    status: str | None = None
    decided: str = ""


@dataclass
class Condition:
    code: str
    title: str
    intro: str
    scope: str
    columns: list[dict]
    # (functions text, scenario code, scenario, procedure lines, PIC) per procedure row, in the
    # tab's order.
    rows: list[tuple[str, str, str, list[str], str]]
    # Per business critical function: name, the condition fields (column code -> value) and the
    # procedures that apply to it per scenario code.
    per_function: list[tuple[str, dict, dict[str, list[str]]]] = field(default_factory=list)


@dataclass
class BcpDocument:
    """Everything the Word and the PDF print, already as text."""

    ref_no: str
    name: str
    unit: str
    status: str
    final: bool
    version: str
    version_date: str
    template_label: str
    directorate: str
    sub_directorate: str
    bia_ref_no: str
    main: Site
    alt: Site
    coordinator: str
    history: list[tuple[str, str, str, str]]
    objective: str
    reasons: str
    background: str
    rational: list[str]
    changes: list[tuple[str, str, str]]
    signers: list[Signer]
    standard: dict[str, str]
    glossary: list[tuple[str, str]]
    # Level of Disruption of the configuration: {"levels": [...], "criteria": [...]}.
    lod: dict
    chapters: list[tuple[str, str, list[tuple[str, str, str, str, str]]]]
    recovery: list[tuple[str, str, str, str]]
    conditions: list[Condition]
    imt: list[tuple[str, str, str, str, str]]
    rtf: list[tuple[str, str, str, str, str]]
    staff_alt: list[tuple[str, str, str, str]]
    staff_main: list[tuple[str, str, str, str]]
    director: dict
    cct_head: dict
    # Ketua and Ketua Alternatif of IMT and RTF for the escalation chart (Lampiran 5):
    # "imt_lead", "imt_alternate", "rtf_lead", "rtf_alternate" -> (name, mobile phone).
    leads: dict[str, tuple[str, str]]
    internal: list[tuple[str, str, str, str]]
    external: list[tuple[str, str, str, str, str, str]]
    emergency: list[tuple[str, str, str]]
    needs: list[tuple[str, str, str]]
    checklist: list[tuple[str, str, str]]
    min_staff: list[tuple[str, str, str, str]]
    images: dict[str, tuple[bytes, str]]
    notes: dict[str, str]


def lines(text: str | None) -> list[str]:
    """Text as the template's paragraphs: one per line, list dashes dropped, blanks skipped."""
    out = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if line.startswith(("- ", "• ")):
            line = line[2:].strip()
        if line:
            out.append(line)
    return out


def _unit_text(text: str | None, values: dict[str, str]) -> str:
    """The configuration's standard text with its placeholders ({unit_name}, {group},
    {directorate}, schemas/bcp/config.py) filled for this BCP."""
    out = text or ""
    for key, value in values.items():
        out = out.replace("{" + key + "}", value)
    return out


def _name(user_id: int | None) -> str:
    user = db.session.get(User, user_id) if user_id else None
    return (user.display_name or user.email or "") if user else ""


def _site(raw: dict | None) -> Site:
    raw = raw or {}
    return Site(
        building=raw.get("building") or "",
        floor_room=raw.get("floor_room") or "",
        address=raw.get("address") or "",
        phone=raw.get("phone") or "",
        ext=raw.get("ext") or "",
        fax=raw.get("fax") or "",
        work_from_home=raw.get("mode") == "work_from_home",
    )


def _signers(plan: BcpPlan, payload: dict) -> list[Signer]:
    """The sign-off as submitted (with decisions), or as it would be submitted for a draft."""
    if plan.signoffs:
        return [
            Signer(
                group=row.step_group,
                title=row.title,
                name=row.name or _name(row.user_id),
                position=row.position or "",
                status=row.status,
                decided=id_date(local(row.decided_at).date()) if row.decided_at else "",
            )
            for row in sorted(plan.signoffs, key=lambda s: s.seq)
        ]
    return [
        Signer(
            group=step["group"],
            title=step["title"],
            name=step.get("name") or (step["user"] or {}).get("display_name") or "",
            position=step.get("position") or (step["user"] or {}).get("job_title") or "",
        )
        for step in signers.steps(plan, payload)
    ]


def _apps(fn) -> tuple[str, str]:
    apps = fn.apps or []
    names = ", ".join(app.get("name") or "" for app in apps if app.get("name"))
    rtos = ", ".join(app.get("rto") or "" for app in apps if app.get("rto"))
    return names, rtos


def _conditions(
    plan: BcpPlan, payload: dict, critical: list, values: dict[str, str]
) -> list[Condition]:
    names = {fn.id: fn.name for fn in plan.functions}
    out = []
    for cond in payload["workaround"]["conditions"]:
        if not cond["active"]:
            continue
        code = cond["code"]
        rows = sorted(
            (r for r in plan.workarounds if r.condition_code == code), key=lambda r: r.seq
        )
        printed = []
        for row in rows:
            targets = row.functions if row.functions is not None else "all"
            if targets == "all" or not isinstance(targets, list):
                fn_text = "Seluruh fungsi bisnis kritikal"
            else:
                fn_text = ", ".join(names.get(int(i), "") for i in targets if names.get(int(i)))
            printed.append(
                (
                    fn_text,
                    row.scenario_code or "",
                    row.scenario_name,
                    lines(_unit_text(row.procedure, values)),
                    row.pic,
                )
            )
        per_function = []
        for fn in critical:
            by_scenario: dict[str, list[str]] = {}
            for row in rows:
                targets = row.functions if row.functions is not None else "all"
                if targets == "all" or fn.id in [int(i) for i in targets or []]:
                    by_scenario.setdefault(row.scenario_code or "", []).extend(
                        lines(_unit_text(row.procedure, values))
                    )
            per_function.append((fn.name, (fn.fields or {}).get(code, {}), by_scenario))
        out.append(
            Condition(
                code=code,
                title=cond["title"],
                intro=_unit_text(cond.get("intro"), values),
                scope=cond.get("scope") or "per_function",
                columns=[c for c in cond["columns"] if c["active"]],
                rows=printed,
                per_function=per_function,
            )
        )
    return out


def _people(plan: BcpPlan, team: str, roles: dict[str, str]) -> list:
    rows = sorted((p for p in plan.people if p.team == team), key=lambda p: p.seq)
    return [
        (
            p.name,
            p.position or "",
            roles.get(p.crisis_role or "", p.crisis_role or ""),
            p.phone_mobile or "",
            p.phone_office or "",
        )
        for p in rows
    ]


def _role_labels(payload: dict, team: str) -> dict[str, str]:
    team_label = team.upper()
    return {
        role["code"]: (
            f"{role['label']} {team_label}" if role["code"] != "member" else role["label"]
        )
        for role in payload["crisis_teams"].get(team, [])
    }


def _leads(plan: BcpPlan) -> dict[str, tuple[str, str]]:
    out: dict[str, tuple[str, str]] = {}
    for person in sorted(plan.people, key=lambda p: p.seq):
        key = f"{person.team}_{person.crisis_role}"
        if person.team in ("imt", "rtf") and person.crisis_role in ("lead", "alternate"):
            out.setdefault(key, (person.name, person.phone_mobile or ""))
    return out


def _images(plan: BcpPlan) -> dict[str, tuple[bytes, str]]:
    from . import images

    return {
        row.purpose: (row.data, row.content_type)
        for row in plan.attachments
        if row.purpose in images.PURPOSES
    }


def build(plan: BcpPlan) -> BcpDocument:
    cfg = config.load(plan.config_version_id)
    payload = cfg.payload
    unit = (plan.org_group or plan.name or "").strip()
    values = {
        "unit_name": unit,
        "group": plan.org_group or "",
        "directorate": plan.directorate or "",
    }
    standard = {key: _unit_text(text, values) for key, text in payload["standard_text"].items()}
    workaround_categories = payload["scope"]["workaround_categories"]
    in_bia = sorted((fn for fn in plan.functions if fn.in_bia), key=lambda f: f.seq)
    critical = [fn for fn in in_bia if fn.category in workaround_categories]

    chapters = []
    for chapter in payload["scope"].get("chapter_categories", []):
        rows = []
        for no, fn in enumerate((f for f in in_bia if f.category == chapter["category"]), 1):
            apps, rtos = _apps(fn)
            rows.append((str(no), fn.name, apps, fn.expected_mtd or "", rtos))
        chapters.append((chapter["title"], chapter.get("definition") or "", rows))

    recovery = sorted(
        critical, key=lambda f: (f.recovery_priority or 999, f.recovery_order or 999, f.seq)
    )
    history = [
        (row.version_label, id_date(row.date), row.changed_sections, row.revised_by)
        for row in sorted(plan.history, key=lambda h: h.seq)
    ]
    proposal = plan.proposal or {}
    contacts = sorted(plan.contacts, key=lambda c: c.seq)
    readiness = sorted(plan.readiness, key=lambda r: r.seq)
    escalation = plan.escalation or {}
    document = payload.get("document") or {}
    locations = plan.locations or {}
    final_day = local(plan.finalised_at).date() if plan.finalised_at else local_today()
    return BcpDocument(
        ref_no=plan.ref_no,
        name=plan.name or "",
        unit=unit,
        status=plan.status,
        final=plan.status == "final",
        version=f"{plan.doc_version}.0",
        version_date=id_date(final_day),
        template_label=document.get("template_label") or "",
        directorate=plan.directorate or "",
        sub_directorate=plan.sub_directorate or "",
        bia_ref_no=plan.bia_ref_no or "",
        main=_site(locations.get("main")),
        alt=_site(locations.get("alt")),
        coordinator=_name(plan.coordinator_id),
        history=history,
        objective=standard.get("proposal_objective", ""),
        reasons=standard.get("proposal_reasons", ""),
        background=standard.get("proposal_background", ""),
        rational=lines(proposal.get("rational")),
        changes=[
            (c.get("before") or "", c.get("after") or "", c.get("rationale") or "")
            for c in proposal.get("changes") or []
        ],
        signers=_signers(plan, payload),
        standard=standard,
        glossary=[(g["term"], g["definition"]) for g in payload.get("glossary", [])],
        lod=payload.get("lod") or {},
        chapters=chapters,
        recovery=[
            (
                str(fn.recovery_priority or ""),
                str(fn.recovery_order or ""),
                fn.name,
                fn.recovery_unit or unit,
            )
            for fn in recovery
        ],
        conditions=_conditions(plan, payload, critical, values),
        imt=_people(plan, "imt", _role_labels(payload, "imt")),
        rtf=_people(plan, "rtf", _role_labels(payload, "rtf")),
        staff_alt=[row[:2] + row[3:] for row in _people(plan, "staff_alt", {})],
        staff_main=[row[:2] + row[3:] for row in _people(plan, "staff_main", {})],
        director=escalation.get("director") or {},
        cct_head=escalation.get("cct_head") or {},
        leads=_leads(plan),
        internal=[
            (c.name, c.organization or "", c.phone_mobile or "", c.phone_office or "")
            for c in contacts
            if c.kind == "internal"
        ],
        external=[
            (
                c.organization or "",
                c.service or "",
                c.name,
                c.phone_office or "",
                c.phone_mobile or "",
                c.fax or "",
            )
            for c in contacts
            if c.kind == "external"
        ],
        emergency=[
            (c.name, c.phone_office or c.phone_mobile or "", c.fax or "-")
            for c in contacts
            if c.kind == "emergency"
        ],
        needs=[(r.item, r.note or "", r.quantity or "") for r in readiness if r.kind == "need"],
        checklist=[(r.item, "", r.note or "") for r in readiness if r.kind == "checklist"],
        min_staff=[
            (fn.name, str(fn.min_staff or ""), fn.skills or "", fn.staff_note or "")
            for fn in critical
        ],
        images=_images(plan),
        notes={
            "assembly_main": locations.get("assembly_note_main") or "",
            "assembly_alt": locations.get("assembly_note_alt") or "",
            "layout": locations.get("layout_note") or "",
        },
    )


def filename(doc: BcpDocument, extension: str) -> str:
    """`BCP-2026-0001 v1.0 Payment Operations.docx`, safe for a download name."""
    from ..sanitize import clean_filename

    draft = "" if doc.final else " DRAFT"
    name = clean_filename(f"{doc.ref_no} v{doc.version} {doc.unit}{draft}.{extension}")
    return name or f"BCP.{extension}"


def export(plan: BcpPlan, extension: str, actor: User) -> tuple[bytes, str]:
    """The BCP as Word (`docx`, final BCPs only) or PDF, with its download name. The download is
    audited as `bcp.exported`, like the other BCP exports."""
    from . import document_docx, document_pdf

    if extension == "docx" and plan.status not in WORD_STATUSES:
        raise Conflict(
            "The Word is the signed BCP, so it is ready once the BCP is final. "
            "Download the PDF to preview this BCP."
        )
    doc = build(plan)
    content = document_docx.render(doc) if extension == "docx" else document_pdf.render(doc)
    audit.record(
        "bcp.exported",
        actor,
        target=plan,
        detail={"ref_no": plan.ref_no, "format": extension, "view": "document"},
    )
    return content, filename(doc, extension)
