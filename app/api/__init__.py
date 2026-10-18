from flask import Blueprint

api_bp = Blueprint("api", __name__)

from . import health, scca, users  # noqa: E402, F401
