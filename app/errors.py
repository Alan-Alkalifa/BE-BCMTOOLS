from flask import Flask, current_app, jsonify
from pydantic import ValidationError
from werkzeug.exceptions import HTTPException

ERROR_CODES = {401: "unauthenticated", 403: "forbidden", 409: "conflict", 429: "too_many_requests"}


class ValidationFailed(Exception):
    # The `error` the API answers with; a subclass can name its own (e.g. window_closed).
    code = "validation_failed"

    def __init__(self, details: dict[str, str]):
        super().__init__(details)
        self.details = details


def _http_error(error: HTTPException):
    code = ERROR_CODES.get(error.code, error.name.lower().replace(" ", "_"))
    if error.code == 409:
        return jsonify(error=code, message=error.description), error.code
    if error.code == 403 and error.description != type(error).description:
        # A 403 raised with a reason (e.g. "You assess this SCCA…") says why.
        return jsonify(error=code, message=error.description), error.code
    return jsonify(error=code), error.code


def _seal_error(error):
    return jsonify(error="sealed_invalid", message=error.message), 400


def _email_action_error(error):
    return jsonify(error=error.code, message=error.message), error.status_code


def _validation_failed(error: ValidationFailed):
    return jsonify(error=error.code, details=error.details), 422


def _pydantic_error(error: ValidationError):
    details = {".".join(str(p) for p in e["loc"]) or "body": e["msg"] for e in error.errors()}
    return jsonify(error="validation_failed", details=details), 422


def _unhandled_error(error: Exception):
    current_app.logger.exception("Unhandled error")
    return jsonify(error="internal_server_error"), 500


def register_error_handlers(app: Flask) -> None:
    from .services.auth.sealing import SealError
    from .services.bianca.approval import EmailActionError

    app.register_error_handler(HTTPException, _http_error)
    app.register_error_handler(SealError, _seal_error)
    app.register_error_handler(EmailActionError, _email_action_error)
    app.register_error_handler(ValidationFailed, _validation_failed)
    app.register_error_handler(ValidationError, _pydantic_error)
    app.register_error_handler(Exception, _unhandled_error)
