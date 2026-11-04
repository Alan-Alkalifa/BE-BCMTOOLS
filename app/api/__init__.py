from flask import Blueprint

api_bp = Blueprint("api", __name__)

# Each module registers its routes on api_bp when imported.
from .admin import applications, audit, mail, menus, roles, users  # noqa: E402, F401
from .auth import health  # noqa: E402, F401
from .auth import users as auth_users  # noqa: E402, F401
from .ra import admin_config as ra_admin_config  # noqa: E402, F401
from .ra import assessments as ra_assessments  # noqa: E402, F401
from .ra import config as ra_config  # noqa: E402, F401
from .ra import crisis as ra_crisis  # noqa: E402, F401
from .ra import imports as ra_imports  # noqa: E402, F401
from .ra import locations as ra_locations  # noqa: E402, F401
from .ra import workflow as ra_workflow  # noqa: E402, F401
from .scca import access, assessments, config, workflow  # noqa: E402, F401
from .tasks import tasks  # noqa: E402, F401
