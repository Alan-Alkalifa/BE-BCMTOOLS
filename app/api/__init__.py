from flask import Blueprint

api_bp = Blueprint("api", __name__)

# Each module registers its routes on api_bp when imported.
from .admin import (  # noqa: E402, F401
    applications,
    audit,
    mail,
    menus,
    organization,
    organization_imports,
    organization_sources,
    ra_migration,
    roles,
    scca_migration,  # noqa: E402, F401
    users,
)
from .auth import csp as auth_csp  # noqa: E402, F401
from .auth import health  # noqa: E402, F401
from .auth import users as auth_users  # noqa: E402, F401
from .bcp import approval as bcp_approval  # noqa: E402, F401
from .bcp import config as bcp_config  # noqa: E402, F401
from .bcp import monitoring as bcp_monitoring  # noqa: E402, F401
from .bcp import plans as bcp_plans  # noqa: E402, F401
from .bcp import scenario_master as bcp_scenario_master  # noqa: E402, F401
from .bcp import settings as bcp_settings  # noqa: E402, F401
from .bianca import assessments as bianca_assessments  # noqa: E402, F401
from .bianca import bcm_roles as bianca_bcm_roles  # noqa: E402, F401
from .bianca import config as bianca_config  # noqa: E402, F401
from .bianca import control_center as bianca_control_center  # noqa: E402, F401
from .bianca import function_master as bianca_function_master  # noqa: E402, F401
from .bianca import imports as bianca_imports  # noqa: E402, F401
from .bianca import monitoring as bianca_monitoring  # noqa: E402, F401
from .bianca import mtd_master as bianca_mtd_master  # noqa: E402, F401
from .bianca import settings as bianca_settings  # noqa: E402, F401
from .bianca import windows as bianca_windows  # noqa: E402, F401
from .ra import admin_config as ra_admin_config  # noqa: E402, F401
from .ra import assessments as ra_assessments  # noqa: E402, F401
from .ra import config as ra_config  # noqa: E402, F401
from .ra import control_center as ra_control_center  # noqa: E402, F401
from .ra import crisis as ra_crisis  # noqa: E402, F401
from .ra import emergency_places as ra_emergency_places  # noqa: E402, F401
from .ra import historical as ra_historical  # noqa: E402, F401
from .ra import imports as ra_imports  # noqa: E402, F401
from .ra import integrations as ra_integrations  # noqa: E402, F401
from .ra import live_sources as ra_live_sources  # noqa: E402, F401
from .ra import locations as ra_locations  # noqa: E402, F401
from .ra import lookups as ra_lookups  # noqa: E402, F401
from .ra import sites_config as ra_sites_config  # noqa: E402, F401
from .ra import windows as ra_windows  # noqa: E402, F401
from .ra import workflow as ra_workflow  # noqa: E402, F401
from .scca import access, assessments, config, windows, workflow  # noqa: E402, F401
from .scca import control_center as scca_control_center  # noqa: E402, F401
from .scca import imports as scca_imports  # noqa: E402, F401
from .tasks import tasks  # noqa: E402, F401
