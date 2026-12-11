"""RA constants: kinds, rating inputs, sign-off roles and statuses, LCP fields."""

KINDS = ("head_office", "branch")
LEVELS = ("Low", "Medium", "High")
# Ratings are stored as 1-5, 0 for "N/A" (not applicable) and NULL when not filled in yet.
NOT_APPLICABLE = 0
IMPACTS = ("monetary", "human", "reputation", "infrastructure")
GUIDE_SCALES = ("historical", "probability", *IMPACTS)
GROSS_INPUTS = ("historical", "probability", *IMPACTS)
RESIDUAL_INPUTS = ("residual_probability", *(f"residual_{impact}" for impact in IMPACTS))
RATING_INPUTS = (*GROSS_INPUTS, *RESIDUAL_INPUTS)
RESIDUAL_IMPACTS = tuple(f"residual_{impact}" for impact in IMPACTS)
# The inputs each workbook asks for. The branch residual probability is MAX(historical,
# probability), so the after-mitigation probability column is not used for branches.
KIND_INPUTS = {
    "head_office": RATING_INPUTS,
    "branch": ("historical", "probability", *RESIDUAL_IMPACTS),
}
RATING_TEXT_FIELDS = ("mitigation", "action_plan")
CONTACT_KINDS = ("floor_warden", "hospital", "police", "fire_brigade", "other")
# The default sign-off steps of each workbook, in approval order (texts.DEFAULT_ROLES has their
# labels and titles). RA configuration can add, remove, reorder and rename steps per version
# (RaFormulaVersion.signoff_steps); an assessment follows the steps of its version.
KIND_SIGNOFF_ROLES = {
    "head_office": ("prepared_by", "acknowledged_by_unit", "reviewed_by", "acknowledged_by_bcm"),
    # Prepared by the BOSM, approved by the branch manager, reviewed by the NRSOH.
    "branch": ("prepared_by", "approved_by", "reviewed_by"),
}
# Who picks a step's signer (like SCCA's sign-off steps):
# - chosen: the assessor picks the signer on the Sign-off tab;
# - default: the live default signer (RA configuration) is filled in on a new RA, and the
#   assessor can change it;
# - fixed: the live fixed signer signs; it is put on the step at Submit and nobody on the RA
#   changes it (BCM reassigns the step when they are away);
# - lic / licom: the location incident coordinator / commander picked on the Details tab.
SIGNER_MODES = ("chosen", "default", "fixed", "lic", "licom")
TEAM_SIGNER_MODES = {"lic": "lic_user", "licom": "licom_user"}
# When a step signs: always, or only on an RA whose building is new and waiting for approval
# (building_pending). Such an RA can be submitted only when its version has one of these steps;
# the step then signs too (decided at Submit, kept until the RA is returned).
STEP_CONDITIONS = ("always", "building_pending")
# The step the workbook's defaults add for a building waiting for approval.
BUILDING_PENDING_STEP = "building_approval"
# The sign-off boxes on the front sheet of each workbook (the Excel report): 4 and 3.
REPORT_BOXES = {"head_office": 4, "branch": 3}
# Configuration versions (RA configuration): one active per kind, at most one draft per kind,
# the others retired. Assessments keep the version they were created on.
CONFIG_STATUSES = ("draft", "active", "retired")
# A division (the unit working in a building): its critical rating, the SCCA categories, and
# its maximum tolerable downtime band. Both are set once, in RA configuration.
CRITICAL_RATINGS = ("Critical", "Very Important", "Important", "Necessary", "Other")
MTD_BANDS = ("0-4 hours", "4-12 hours", "12-24 hours", "24-48 hours", "> 48 hours")
REF_PREFIXES = {"head_office": "RA", "branch": "RAB"}
# Why an RA is made (like SCCA's assessment reason). Annual review renews the building's last
# final RA; New building is its first RA. ("After a disaster" was dropped on 28 Oct 2026; its
# RAs became Structural change, migration c8e4a2f6d1b3.)
REASONS = {
    "annual_review": "Annual review",
    "new_building": "New building",
    "structural_change": "Structural change",
}
RENEWAL_REASON = "annual_review"
FIRST_REASON = "new_building"
# Like SCCA's System change: the renewal date is chosen (required, at most a year after the
# assessment date); every other reason renews a year after the assessment date.
CUSTOM_DUE_REASON = "structural_change"
# A building's permanent ID: HO-0001 (head office), BR-0001 (branch). Not an RA's code.
LOCATION_CODE_PREFIXES = {"head_office": "HO", "branch": "BR"}
# Sign-off workflow. A draft is editable; submitting locks it and the signers approve one after
# another in KIND_SIGNOFF_ROLES order; returning it (with a comment) unlocks it and clears the
# approvals; the last approval makes it approved.
STATUSES = ("draft", "in_signoff", "approved")
# "accepted": the assessor accepted a return for revision (Need revision → In revision).
SIGNOFF_ACTIONS = ("submitted", "approved", "returned", "accepted", "reassigned")
# LCP-Recovery Team Structure: the Location Recovery Team is level 1, the other teams level 2.
RECOVERY_TEAMS = (
    "location_recovery_team",
    "damage_assessment_team",
    "emergency_response_team",
    "core_support_team",
)
CALL_TREE_LEVELS = (1, 2, 3)
OCCUPANT_FIELDS = (
    "division_id",
    "floor",
    "directorate",
    "unit_name",
    "company",
    "employee_count",
    "disabled_count",
    "pregnant_count",
    "pregnant_due_dates",
    "shift_work",
    "shift_times",
    "mtd",
    "has_bcp",
    "alternate_site",
    "remarks",
)
RECOVERY_TEAM_FIELDS = ("team", "role", "name", "mobile", "home_phone", "user_id")
CALL_TREE_FIELDS = (
    "level",
    "caller",
    "contact_name",
    "division",
    "mobile",
    "home_phone",
    "user_id",
)

# Events on the location map. An event is a hazard (H01-H33, the codes both workbooks
# share) happening at a point, affecting every pinned location within its radius.
# A declared disaster waits for approval (pending) until someone else approves it (open) or
# rejects it (rejected).
CRISIS_STATUSES = ("pending", "open", "closed", "rejected")
# A building's approval: a new building and a deactivation wait for someone else's approval.
LOCATION_APPROVAL_STATUSES = ("pending", "approved", "rejected")
LOCATION_APPROVAL_ACTIONS = ("register", "deactivate")
CRISIS_ACTIONS = ("declared", "updated", "note", "closed", "reopened")
CRISIS_MAX_RADIUS_M = 200_000
# Every hazard is a disaster or an incident (RaHazardType, Administration > Sites configuration >
# Disaster or incident): each has its own menu (Monitoring, Manage, Approval). A hazard without a
# row is a disaster when it is in DISASTER_CATEGORY (Natural disasters, H01-H09), else an incident.
CRISIS_TYPES = ("disaster", "incident")
DISASTER_CATEGORY = "NAT"
# The event guidebook ("playbook" in tables and the API): BCM's standard steps per hazard,
# in three phases.
PLAYBOOK_PHASES = ("immediate", "stabilise", "recover")
# How many alternate places (outside the affected area) an event suggests per location.
ALTERNATE_COUNT = 3
# Review comments on an RA's tabs while it is in approval, as SCCA's (RaComment).
COMMENT_TABS = ("details", "hazards", "summary", "signoff")
# The tab every approver can comment on; the others are for the signer of a step with comments
# on every tab (RA configuration > Sign-off steps).
OPEN_COMMENT_TABS = ("signoff",)
