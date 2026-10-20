from flask import Blueprint

api_bp = Blueprint("api", __name__)

# Each module registers its routes on api_bp when imported.
from .admin import audit, mail, menus, roles, users  # noqa: E402, F401
from .auth import health  # noqa: E402, F401
from .auth import users as auth_users  # noqa: E402, F401
from .scca import assessments, config, workflow  # noqa: E402, F401
