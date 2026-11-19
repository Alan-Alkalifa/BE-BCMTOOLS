"""Excel-derived baseline. Kept separate so migrations can freeze a seed snapshot."""

from ...models.bianca import constants as c


def default_payload() -> dict:
    return {
        "periods": list(c.PERIODS),
        "suggested_mtd": list(c.SUGGESTED_MTD),
        "expected_mtd": [{"value": k, "category": v} for k, v in c.BF_CATEGORY_BY_MTD.items()],
        "dependency_mtd": list(c.DEPENDENCY_MTD),
        "percentages": list(c.PERCENTAGES),
        "upstream_capacity": list(c.UPSTREAM_CAPACITY),
        "yes_no": list(c.YES_NO),
        "system_usage": list(c.SYSTEM_USAGE),
        "alt_site_strategies": list(c.ALT_SITE_STRATEGIES),
        "frequencies": list(c.FREQUENCIES),
        "scores": list(c.SCORES),
        "loss_alert_idr": c.LOSS_ALERT_IDR,
        "score_alert": c.SCORE_ALERT,
        "hours_per_day": 24,
        "days_per_week": 7,
        "max_functions": c.MAX_FUNCTIONS,
        "it_slots": c.IT_SLOTS,
        "dependency_slots": c.DEPENDENCY_SLOTS,
        "staff_grades": [
            {
                "code": "staff_senior",
                "label": "Senior Management",
                "min_level": 1,
                "max_level": 3,
                "active": True,
                "requires_note": False,
            },
            {
                "code": "staff_middle",
                "label": "Middle Management",
                "min_level": 4,
                "max_level": 5,
                "active": True,
                "requires_note": False,
            },
            {
                "code": "staff_manager",
                "label": "Executive–Manager",
                "min_level": 6,
                "max_level": 9,
                "active": True,
                "requires_note": False,
            },
            {
                "code": "staff_non_staff",
                "label": "Non Staff–Staff",
                "min_level": 10,
                "max_level": 11,
                "active": True,
                "requires_note": False,
            },
            {
                "code": "staff_others",
                "label": "Others",
                "min_level": None,
                "max_level": None,
                "active": True,
                "requires_note": True,
            },
        ],
        "signoff_steps": [
            {
                "code": role,
                "title": c.ROLE_TITLES[role],
                "required": True,
                "signer_mode": "creator" if i == 0 else "chosen",
                "user_id": None,
            }
            for i, role in enumerate(c.SIGNOFF_ROLES)
        ],
        "guides": {
            "suggested_mtd": "Select the first period with loss > IDR 4 billion, regulatory "
            "score 3 or customer score 3; otherwise select 4 weeks.",
            "regulatory": "3: breach of laws/regulations; 2: non-compliance with guidelines; "
            "1: no foreseeable breach.",
            "customer": "3: >20% affected; 2: <20% affected; 1: no customer affected. "
            "The exact 20% boundary requires BCM clarification.",
            "recovery": "Planned capacity is not a headcount ratio. Vital records and their "
            "location are mandatory for Business Critical functions.",
            "attestation": "I confirm this BIA is accurate and will be reviewed when the "
            "organization, location, processes, technology or suppliers change.",
        },
    }
