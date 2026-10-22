"""RA models (RA and RA Branch). `from app.models.ra import X` works for every constant and model.

Reference data (hazards, rating guides, the risk matrix) is versioned like the SCCA formula, so
a new workbook version can be seeded without changing the results of older assessments.

Two workbooks share these tables, told apart by `kind`:
- head_office: the HO workbook. Gross risk and residual (after mitigation) risk per hazard.
- branch: the Cabang workbook (RA Branch). One residual risk per hazard: the probability is
  rated as is and the impact after mitigation; there is no gross impact.
"""

from .assessment import (
    RaAssessment,
    RaRating,
    RaSettings,
    RaSignoff,
    RaSignoffEvent,
)
from .config import (
    RaFormulaVersion,
    RaHazard,
    RaHazardCategory,
    RaMitigationExample,
    RaRatingGuide,
    RaRiskMatrix,
)
from .constants import (
    ALTERNATE_COUNT,
    CALL_TREE_FIELDS,
    CALL_TREE_LEVELS,
    CONTACT_KINDS,
    CRISIS_ACTIONS,
    CRISIS_MAX_RADIUS_M,
    CRISIS_STATUSES,
    GROSS_INPUTS,
    GUIDE_SCALES,
    IMPACTS,
    KIND_INPUTS,
    KIND_SIGNOFF_ROLES,
    KINDS,
    LEVELS,
    NOT_APPLICABLE,
    OCCUPANT_FIELDS,
    PLAYBOOK_PHASES,
    RATING_INPUTS,
    RATING_TEXT_FIELDS,
    RECOVERY_TEAM_FIELDS,
    RECOVERY_TEAMS,
    REF_PREFIXES,
    RESIDUAL_IMPACTS,
    RESIDUAL_INPUTS,
    SIGNOFF_ACTIONS,
    SIGNOFF_ROLES,
    STATUSES,
    TEAM_SIGNOFF_ROLES,
)
from .crisis import (
    RaCrisisEvent,
    RaCrisisUpdate,
    RaPlaybook,
    RaPlaybookStep,
)
from .location import (
    RaCallTreeEntry,
    RaContact,
    RaLocation,
    RaOccupantUnit,
    RaRecoveryTeamMember,
)

__all__ = [
    "ALTERNATE_COUNT",
    "CALL_TREE_FIELDS",
    "CALL_TREE_LEVELS",
    "CONTACT_KINDS",
    "CRISIS_ACTIONS",
    "CRISIS_MAX_RADIUS_M",
    "CRISIS_STATUSES",
    "GROSS_INPUTS",
    "GUIDE_SCALES",
    "IMPACTS",
    "KINDS",
    "KIND_INPUTS",
    "KIND_SIGNOFF_ROLES",
    "LEVELS",
    "NOT_APPLICABLE",
    "OCCUPANT_FIELDS",
    "PLAYBOOK_PHASES",
    "RATING_INPUTS",
    "RATING_TEXT_FIELDS",
    "RECOVERY_TEAMS",
    "RECOVERY_TEAM_FIELDS",
    "REF_PREFIXES",
    "RESIDUAL_IMPACTS",
    "RESIDUAL_INPUTS",
    "RaAssessment",
    "RaCallTreeEntry",
    "RaContact",
    "RaCrisisEvent",
    "RaCrisisUpdate",
    "RaFormulaVersion",
    "RaHazard",
    "RaHazardCategory",
    "RaLocation",
    "RaMitigationExample",
    "RaOccupantUnit",
    "RaPlaybook",
    "RaPlaybookStep",
    "RaRating",
    "RaRatingGuide",
    "RaRecoveryTeamMember",
    "RaSettings",
    "RaRiskMatrix",
    "RaSignoff",
    "RaSignoffEvent",
    "SIGNOFF_ACTIONS",
    "SIGNOFF_ROLES",
    "STATUSES",
    "TEAM_SIGNOFF_ROLES",
]
