from flask import Blueprint, current_app, jsonify, session
from sqlalchemy import text

from .auth import login_required
from .extensions import db

api_bp = Blueprint("api", __name__)


@api_bp.get("/health")
def health():
    return jsonify(status="ok", version=current_app.config["APP_VERSION"])


@api_bp.get("/health/ready")
def ready():
    db.session.execute(text("SELECT 1"))
    return jsonify(status="ready")


@api_bp.get("/me")
@login_required
def me():
    return jsonify(session["user"])
