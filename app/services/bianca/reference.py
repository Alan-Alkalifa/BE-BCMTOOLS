"""Reference-only additions from BIA_terisi.xlsx; never rewrite published JSON."""

import json
from copy import deepcopy
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from ...models.bianca import constants as c
from .location_choices import DEFAULT_LABELS


def supplementary_payload(payload: dict) -> dict:
    result = deepcopy(payload)
    result.setdefault("office_location_labels", DEFAULT_LABELS.copy())
    result.setdefault("mtd_options", None)
    result.setdefault("suggested_mtd_by_period", {})
    result.setdefault("suggested_mtd_fallback", None)
    result.setdefault("review_period_months", 12)
    result.setdefault("window_reasons", {"new_group": "all_year", "annual_review": "all_year"})
    step_codes = [s["code"] for s in result.get("signoff_steps", []) if isinstance(s, dict)]
    default_targets = [code for code in ("group_head", "bcm_head") if code in step_codes]
    if not default_targets and len(step_codes) > 1:
        default_targets = [step_codes[-1]]
    result.setdefault(
        "shared_bia_approval",
        {
            "require_approval": True,
            "origin_steps": [],
            "target_steps": default_targets,
        },
    )
    defaults = {
        "Business Critical": ["Dedicated BCP Site", "Split Operations for BAU Activities"],
        "Important": ["Reciprocal BCP Site"],
        "Others": ["Work from Home/ Place with Internet/ Office Network Connection"],
    }
    result.setdefault(
        "alternate_site_by_category",
        {
            category: [s for s in choices if s in result.get("alt_site_strategies", [])]
            for category, choices in defaults.items()
        },
    )
    capacities = result.get("upstream_capacity", [])
    for key in ("generic_values", "downstream_capacity", "expected_support_capacity"):
        result.setdefault(key, list(capacities))
    result.setdefault(
        "financial_bands",
        [
            {
                "code": "very_high",
                "label": "Very High",
                # The workbook's wording, kept: a version without stored bands shows it.
                "description": "IDR 4 Billion",
                "min_idr": 4_000_000_000,
            },
            {
                "code": "high",
                "label": "High",
                "description": "≥ IDR 2 Billion – IDR 4 Billion",
                "min_idr": 2_000_000_000,
                "max_idr": 4_000_000_000,
            },
            {
                "code": "medium",
                "label": "Medium",
                "description": "≥ IDR 300 Million – IDR 2 Billion",
                "min_idr": 300_000_000,
                "max_idr": 2_000_000_000,
            },
            {
                "code": "low",
                "label": "Low",
                # The workbook (REFERENCE, Part 1 B77): "> IDR 200 Million – IDR 300 Million".
                "description": "> IDR 200 Million – IDR 300 Million",
                "min_idr": 200_000_000,
                "max_idr": 300_000_000,
            },
            {
                "code": "very_low",
                "label": "Very Low",
                "description": "< IDR 200 Million",
                "min_idr": 0,
                "max_idr": 200_000_000,
            },
        ],
    )
    result.setdefault(
        "impact_matrix",
        # The workbook's wording (REFERENCE, Part 1 B77: Potential Regulatory Impact Matrix and
        # Potential Customer Service Impact Matrix).
        [
            {
                "score": 3,
                "regulatory": "Breach of laws and/or regulations (other than the below) including "
                "requirements issued by the local Bank Regulators",
                "customer": "> 20% of business unit's customer base affected by disaster",
            },
            {
                "score": 2,
                "regulatory": "Non-compliance with guidelines and/ or requirements (i.e. best "
                "practices) issued by the Internal/ local Bank Associations/ local Bank Regulators",
                "customer": "< 20% of business unit's customer base affected by disaster",
            },
            {
                "score": 1,
                "regulatory": "No foreseeable breach and/or non-compliance issues",
                "customer": "No customer affected by the disaster",
            },
        ],
    )
    if "guides" in result:
        result["guides"] = {**REFERENCE_GUIDES, **result["guides"]}
    from .email_templates import normalize as normalize_email_templates

    result["email_templates"] = normalize_email_templates(result.get("email_templates"))
    return result


def item_identity(key: str, code: str) -> dict:
    # Excel has an explicit ID YesNo column. Other masters have row numbers, not IDs.
    identity = {"Yes": "1", "No": "0"}.get(code) if key == "yes_no" else None
    workbook_percentages = ["0%", "10%", "100%", *[f"{n}%" for n in range(20, 100, 10)]]
    masters = {
        "periods": c.PERIODS,
        "suggested_mtd": c.SUGGESTED_MTD,
        "dependency_mtd": c.DEPENDENCY_MTD,
        "percentages": workbook_percentages,
        "generic_values": [*workbook_percentages, "NA", "SLA"],
        "upstream_capacity": [*workbook_percentages, "NA", "SLA"],
        "downstream_capacity": [*workbook_percentages, "NA", "SLA"],
        "expected_support_capacity": [*workbook_percentages, "NA", "SLA"],
        "system_usage": c.SYSTEM_USAGE,
        "alt_site_strategies": c.ALT_SITE_STRATEGIES,
        "frequencies": c.FREQUENCIES,
    }
    values = masters.get(key, ())
    if identity is None and code in values:
        identity = str(list(values).index(code) + 1)
    return {
        "id": identity or str(uuid5(NAMESPACE_URL, f"bianca:{key}:{code}")),
        "value": code,
        "data_type": "string",
    }


def reference_list_items(payload: dict) -> dict:
    """Read-only projections; mapping and scores each keep one editable source."""
    return {
        "expected_mtd": [
            {
                **item_identity("dependency_mtd", row["value"]),
                "active": True,
                "detail": row["category"],
            }
            for row in payload["expected_mtd"]
        ]
        + [
            {
                **item_identity("dependency_mtd", code),
                "active": False,
                "detail": "Workbook reference only: no business function category is defined.",
            }
            for code in ("NA", "SLA")
        ],
        "scores": [
            {
                "id": str(score),
                "value": score,
                "data_type": "integer",
                "active": True,
                "detail": "See Impact and MTD for score definitions.",
            }
            for score in payload["scores"]
        ],
    }


def imported_frequency(value, cfg):
    """Keep historical choices; accept the workbook's alternate spelling if needed."""
    if value not in cfg.FREQUENCIES and value in {"Quartly", "Quarterly"}:
        alias = "Quarterly" if value == "Quartly" else "Quartly"
        if alias in cfg.FREQUENCIES:
            return alias
    return value


REFERENCE_GUIDES = {
    **json.loads(Path(__file__).with_name("field_notes.json").read_text(encoding="utf-8")),
    "expected_mtd": "Select an Expected MTD equal to or shorter than the Suggested MTD, "
    "based on business and regulatory requirements. MTD includes time to declare BCP/DRP "
    "activation and time to recover the business function.",
    "it_dependency": "DAAT = Expected MTD − system RTO − backlog clearing time. Enter 0 "
    "when there is no backlog. Explain a critical gap when RTO > MTD, there is no workaround, "
    "and the system has Full Dependency. When RTO is equal to or greater than MTD, explain "
    "the process workaround or justification.",
    "non_it_dependency": "Upstream capacity should be at least the function's planned "
    "capacity, and upstream MTD no longer than the function's MTD. Explain lower capacity "
    "or longer dependency MTD. For external parties use SLA if continuity is agreed, "
    "otherwise NA. Use NA when there is no upstream/downstream dependency.",
    "alternate_site": "Business Critical: Dedicated BCP Site or Split Operations. Important: "
    "Reciprocal BCP Site. Others: Work from Home or a place with Internet/office network. "
    "Planned capacity does not determine the proportion of staff required. Alternate-site "
    "resource requirements exclude WFH.",
    "risk_assessment": "Attach the current organization structure. If Business Continuity "
    "Risk Assessment has not been completed for the location, the Head of Sub Directorate "
    "coordinates its completion or consults BCM.",
    "critical_timings": "Identify the critical function, frequency, critical timing/deadline "
    "and activities to perform. The workbook contains both Quartly and Quarterly. Import accepts "
    "the alternate spelling when only one of the two is configured.",
}

ATTESTATION = "\n\n".join(
    [
        (
            "1. Dengan ini saya menyatakan bahwa BIA ini merupakan assessment yang benar dan "
            "akurat untuk fungsi bisnis kami. BIA ini akan ditinjau dan diperbaharui untuk "
            "mencerminkan perubahan dalam struktur organisasi, lokasi kerja, proses pada fungsi "
            "bisnis, teknologi dan sistem aplikasi dan atau lingkungan bisnis eksternal seperti "
            "vendor dan pemasok utama."
        ),
        (
            "2. Dalam melakukan analisa dampak terhadap bisnis dan pengembangan strategi "
            "pemulihan bisnis, semua risiko yang terkait dengan fungsi bisnis sudah "
            "dipertimbangkan."
        ),
        (
            "3. Saya bertanggung jawab secara penuh untuk memastikan bahwa BIA ini diperbaharui "
            "pada waktunya, memahami sepenuhnya informasi BIA dan memiliki strategi pemulihan "
            "sebagaimana tertulis pada BIA ini. Unit kerja BCM telah terinformasi dengan baik "
            "terhadap setiap perubahan yang dilakukan."
        ),
        (
            "4. Sudah melakukan sosialisasi atau briefing mengenai BCM (Penunjukan BCM "
            "Coordinator, dan Strategi Pemulihan apabila terjadi gangguan - Part 3 Kuesioner BIA) "
            "selama pertemuan unit kerja secara periodik."
        ),
        (
            "5. Sudah mengkaji ulang dan menilai implementasi BCM Program (BCP & Uji cobanya) "
            "pada vendor utama (jika mempunyai vendor)."
        ),
    ]
)


def workbook_guidance(cfg) -> list[list]:
    """The saved version's guidance, including the impact matrices shown on the web."""
    rows = [
        ["BIA configuration", cfg.code],
        ["Financial loss alert (IDR)", cfg.LOSS_ALERT_IDR],
        ["Impact score alert", cfg.SCORE_ALERT],
    ]
    rows.extend([key.replace("_", " ").capitalize(), value] for key, value in cfg.GUIDES.items())
    rows.extend(
        [category + " alternate sites", ", ".join(strategies)]
        for category, strategies in cfg.ALTERNATE_SITE_BY_CATEGORY.items()
    )
    rows.extend([band["label"], band["description"]] for band in cfg.FINANCIAL_BANDS)
    labels = cfg.OFFICE_LOCATION_LABELS
    rows.append(
        [
            "Office location types",
            f"{labels['work_from_home']}: no address or floor. "
            f"{labels['hyspace']}: select a site if known; floor is optional.",
        ]
    )
    rows.extend(
        [f"Suggested MTD — {period}", value]
        for period, value in getattr(cfg, "SUGGESTED_MTD_BY_PERIOD", {}).items()
    )
    if fallback := getattr(cfg, "SUGGESTED_MTD_FALLBACK", None):
        rows.append(["Suggested MTD fallback", fallback])
    for impact in cfg.IMPACT_MATRIX:
        rows.append([f"Regulatory impact {impact['score']}", impact["regulatory"]])
        rows.append([f"Customer impact {impact['score']}", impact["customer"]])
    return rows
