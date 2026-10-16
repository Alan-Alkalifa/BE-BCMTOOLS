from flask import jsonify, session

from ..auth import login_required
from . import api_bp


@api_bp.get("/me")
@login_required
def me():
    return jsonify(session["user"])
