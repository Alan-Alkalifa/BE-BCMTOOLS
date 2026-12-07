"""BIANCA constants: the lists and tables of the BIA workbook (Template BIA Ver 4.1).

The values are the workbook's own master sheets (MST_MTD Time, BIA Category, MST_Generic Value,
MST System Usage, MST Recovery Strategy, MST Frecuency), kept in the workbook's order. The
application and office-location masters are NOT here: they come from the database
(`applications`, `ra_locations`).
"""

# The workbook has room for 30 business functions (rows 10-69 of Part 1, two rows each).
MAX_FUNCTIONS = 30  # the rows of the Excel template
MAX_FUNCTIONS_WEB = 500  # the web form: no practical limit
# Part 2a gives each function four IT-application rows, Part 2b four dependency rows: the rows
# of the Excel template. The web and the workbook's "More" sheets take more (MoM 7 Dec), up to
# a safe limit per function.
IT_SLOTS = 4
DEPENDENCY_SLOTS = 4
MAX_IT_SYSTEMS = 50
MAX_DEPENDENCY_ROWS = 50

# Part 1 impact periods, in column order (D:K money, M:T scores).
PERIODS = ("4 hours", "Day 1", "Day 2", "Day 3", "Week 1", "Week 2", "Week 3", "Week 4")
# The cell turns red above this cumulative loss (conditional format D10:K69), and a score of
# 3 is highlighted (M10:T69).
LOSS_ALERT_IDR = 4_000_000_000
SCORE_ALERT = 3
SCORES = (1, 2, 3)

# MST_MTD Time, column "Suggested" (Part 1 dropdown).
SUGGESTED_MTD = (
    "4 hours",
    "1 day",
    "2 days",
    "3 days",
    "1 week",
    "2 weeks",
    "3 weeks",
    "4 weeks",
)

# BIA Category: Expected MTD -> Business Function Category (Part 2a VLOOKUP).
BF_CATEGORY_BY_MTD = {
    "1 hour": "Business Critical",
    "3 hours": "Business Critical",
    "2 hours": "Business Critical",
    "4 hours": "Business Critical",
    "6 hours": "Important",
    "8 hours": "Important",
    "12 hours": "Important",
    "13 hours": "Important",
    "1 day": "Important",
    "2 days": "Others",
    "3 days": "Others",
    "1 week": "Others",
    "2 weeks": "Others",
    "3 weeks": "Others",
    "4 weeks": "Others",
}
# The defaults of the MTD master (bianca_mtds): the workbook's lists, as seeded by the migration
# and offered until BCM changes them in Master data > Master MTD. Not used by the forms: they
# read the master.
EXPECTED_MTD = tuple(BF_CATEGORY_BY_MTD)
BF_CATEGORIES = ("Business Critical", "Important", "Others")
# MST_MTD Time, "UpDownStream": the same, plus NA and SLA (Part 2b).
DEPENDENCY_MTD = (*EXPECTED_MTD, "NA", "SLA")

# MST_Generic Value.
PERCENTAGES = tuple(f"{n}%" for n in range(0, 101, 10))
UPSTREAM_CAPACITY = (*PERCENTAGES, "NA", "SLA")
YES_NO = ("Yes", "No")

# MST System Usage (Part 2a, columns M and U).
SYSTEM_USAGE = ("Minimal Dependency", "Full Dependency", "Partial Dependency")
FULL_DEPENDENCY = "Full Dependency"

# MST Recovery Strategy (Part 3, "Recommended Alternate Site Strategy").
ALT_SITE_STRATEGIES = (
    "Hyspace",
    "Split Operations for BAU Activities",
    "Reciprocal BCP Site",
    "Work from Home/ Place with Internet/ Office Network Connection",
    "Dedicated BCP Site",
)

# MST Frecuency (Part 4). The workbook's spelling "Quartly" is kept next to "Quarterly".
FREQUENCIES = (
    "Semi-annually",
    "NA",
    "Daily",
    "Annually",
    "Quartly",
    "By Request",
    "Based on Project Timeline",
    "Specific Date / Deadline",
    "Every 2 weeks",
    "BiMonthly",
    "Adhoc",
    "Biannually",
    "Periodically",
    "Monthly",
    "Quarterly",
    "Continuously",
    "Weekly",
)

# Sign Off Page: who signs, in order. The BCM Coordinator ("Prepared by") prepares and submits;
# the other three approve in turn.
SIGNOFF_ROLES = ("bcm_coordinator", "group_head", "head_of", "bcm_head")
APPROVER_ROLES = SIGNOFF_ROLES[1:]
ROLE_TITLES = {
    "bcm_coordinator": "BCM Coordinator / RTF (Prepared by)",
    "group_head": "Group Head / IMT (Acknowledged by)",
    "head_of": "Head of (Approved by)",
    "bcm_head": "BCM Head (Received by)",
}

# Assessment status, as SCCA names them: draft -> in_approval (waiting on `pending_role`) -> final.
# A running BIA (draft or in_approval) becomes `invalid` when its unit is renamed, moved or closed
# in the organization structure (D19, services/bianca/org_impact.py): read-only from then on.
STATUSES = ("draft", "in_approval", "final", "invalid")
# `closed`: a step still waiting when the BIA became invalid.
SIGNOFF_STATUSES = ("pending", "approved", "rejected", "closed")
INPUT_METHODS = ("web", "excel")

# RA Questionnaire: the grades the head count is split into (E10:E15; E16 = their total).
STAFF_GRADES = {
    "staff_senior": "Senior Management (U1-U3)",
    "staff_middle": "Middle Management (U4-U5)",
    "staff_manager": "Executive - Manager (U6-U9)",
    "staff_non_staff": "Non Staff - Staff (U10-U11)",
    "staff_others": "Others (Please Specify)",
}
