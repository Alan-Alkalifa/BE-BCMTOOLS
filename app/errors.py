from flask import Flask, current_app, jsonify
from werkzeug.exceptions import HTTPException

ERROR_CODES = {401: "unauthenticated", 403: "forbidden"}


def _http_error(error: HTTPException):
    code = ERROR_CODES.get(error.code, error.name.lower().replace(" ", "_"))
    return jsonify(error=code), error.code


def _unhandled_error(error: Exception):
    current_app.logger.exception("Unhandled error")
    return jsonify(error="internal_server_error"), 500


def register_error_handlers(app: Flask) -> None:
    app.register_error_handler(HTTPException, _http_error)
    app.register_error_handler(Exception, _unhandled_error)
