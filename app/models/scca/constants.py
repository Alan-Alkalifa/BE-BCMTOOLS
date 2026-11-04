"""SCCA codes and limits: categories, V4.2 choices and steps, statuses, attachment rules."""

from sqlalchemy import (
    Numeric,
)

CATEGORIES = ("Critical", "Very Important", "Important", "Necessary", "Other")
ASSESSMENT_REASONS = ("new_application", "annual_review", "system_change")
# Workbook: "On Premises/ SaaS/ PaaS/ IaaS". "On-premise" is the stored value for On Premises.
DEPLOYMENT_MODELS = ("On-premise", "SaaS", "PaaS", "IaaS")
BUSINESS_DAYS = ("Mon-Fri", "Mon-Sat", "Mon-Sun")
BUSINESS_HOURS = ("08-18", "08-21", "00-24")
DIMENSIONS = ("C", "I", "A", "P")
OVERRIDE_TYPES = ("upgrade", "downgrade")
DIRECTIONS = ("upstream", "downstream")
DEPENDENCIES = ("Full", "Partial", "No")
RECOVERY_KINDS = ("current_it", "business", "regulatory", "cimbn_standard", "final")
# 1-24 h, plus 36/48/72 h so the Necessary (24-48 h) and Other (> 48 h) MTD bands fit.
RECOVERY_EXTRA_HOURS = (36, 48, 72)
RECOVERY_HOURS = (
    "NA",
    *(str(hour) for hour in range(1, 25)),
    *(str(hour) for hour in RECOVERY_EXTRA_HOURS),
)
RECOVERY_RPO = ("LDB", "NA", "LST")
RECOVERY_HA = ("Yes (Prod)", "Active - Active", "Active - Passive", "No")
RECOVERY_INSTANCE = ("Shared", "Different")
RECOVERY_DR_TYPES = ("Hot DR", "Warm DR", "Cold DR")
RECOVERY_DR_CAPACITY = ("100%", "50% - 50%", "NA")
PROCESSING_MODES = ("Online", "Batch")
RECOVERY_KIND_FIELDS = {
    "current_it": ("availability_sla", "rto", "rpo", "ha", "dr_capacity", "instance_type"),
    "business": ("availability_sla", "mtd", "rto", "rpo", "dr_capacity"),
    "regulatory": ("mtd", "rto", "rpo"),
    "cimbn_standard": ("availability_sla", "rto", "rpo", "ha", "dr_capacity", "dr_type"),
    "final": ("availability_sla", "mtd", "rto", "rpo", "ha", "dr_capacity"),
}
RECOVERY_KIND_LABELS = {
    "current_it": "Current IT committed values",
    "business": "Business requirements",
    "regulatory": "Regulatory requirements",
    "cimbn_standard": "CIMBN recovery architecture standard",
    "final": "Final system characteristics",
}
RECOVERY_VALUE_FIELDS = (
    "availability_sla",
    "mtd",
    "rto",
    "rpo",
    "ha",
    "dr_capacity",
    "instance_type",
    "dr_type",
)
# V4.2 approval order (seeded into each version's `scca_signoff_steps`; the app reads the
# steps of the SCCA's version, services/scca/config.py). The workbook has 8 boxes;
# "bcm_reviewer" is a BCM tools step after the IT Support PIC. During approval only the BCM
# reviewer, at the BCM reviewer step, comments on the other tabs; everyone else comments on
# Result and sign-off only.
SIGNOFF_ROLES = (
    "system_user_lead",
    "it_support_pic",
    "bcm_reviewer",
    "enterprise_architecture",
    "service_level_mgmt",
    "app_owner_d2",
    "app_owner_d1",
    "it_support_approval",
    "bcm_acknowledgement",
)
REVIEWER_ROLE = "bcm_reviewer"
STATUSES = ("draft", "in_approval", "final")
SIGNOFF_STATUSES = ("pending", "approved", "rejected")
APPROVAL_ACTIONS = (
    "submitted",
    "approved",
    "rejected",
    "recalled",
    "finalised",
    "reassigned",
    "approved_on_behalf",
    "nudged",
    "reminded",
    "escalated",
)
NOTICE_KINDS = ("renewal_90", "renewal_30", "renewal_7", "overdue")
ATTACHMENT_TYPES = {
    "application/pdf": "pdf",
    "image/png": "png",
    "image/jpeg": "jpg",
    "application/vnd.ms-outlook": "msg",
    "message/rfc822": "eml",
}
ATTACHMENT_MAX_BYTES = 10 * 1024 * 1024
COMMENT_TABS = ("details", "rating", "interdependencies", "recovery", "result")
# The tab everyone in the approval can comment on; the others are for the BCM reviewer only.
OPEN_COMMENT_TABS = ("result",)

Score = Numeric(6, 4)


VERSION_STATUSES = ("draft", "active", "retired")
# The choice lists an SCCA configuration version holds (services/scca/config.py).
LIST_CODES = (
    "assessment_reason",
    "deployment_model",
    "business_days",
    "business_hours",
    "category",
    "hours",
    "rpo",
    "ha",
    "instance_type",
    "dr_type",
    "dr_capacity",
    "processing_mode",
    "dependency",
)
SIGNER_MODES = ("chosen", "default", "fixed")
NOTE_KINDS = ("follows", "a3", "i4")
