from pathlib import Path

from flask import Blueprint, Response, render_template_string, send_file, url_for
from swagger_ui_bundle import swagger_ui_path

SPEC_PATH = Path(__file__).with_name("openapi.yaml")

docs_bp = Blueprint("docs", __name__, static_folder=swagger_ui_path, static_url_path="/static")

PAGE = """<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <title>BCM Tools API</title>
    <link rel="stylesheet" href="{{ url_for('docs.static', filename='swagger-ui.css') }}">
    <link rel="icon" href="{{ url_for('docs.static', filename='favicon-32x32.png') }}">
  </head>
  <body>
    <div id="swagger-ui"></div>
    <script src="{{ url_for('docs.static', filename='swagger-ui-bundle.js') }}"></script>
    <script src="{{ url_for('docs.initializer') }}"></script>
  </body>
</html>
"""


@docs_bp.get("/")
def index():
    return render_template_string(PAGE)


@docs_bp.get("/swagger-initializer.js")
def initializer():
    script = (
        "window.ui = SwaggerUIBundle({"
        f"url: '{url_for('docs.spec')}', dom_id: '#swagger-ui', "
        "deepLinking: true, withCredentials: true});"
    )
    return Response(script, mimetype="text/javascript")


@docs_bp.get("/openapi.yaml")
def spec():
    return send_file(SPEC_PATH, mimetype="application/yaml")
