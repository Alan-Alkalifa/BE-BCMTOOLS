"""Content-Security-Policy violation reports from the browser (the frontend's report-only CSP
names this endpoint). Each violation is logged, so the policy can be tightened from real data
before it is enforced. Public, like the browser's own report requests: no session, no CSRF."""

import json
import logging
import re

from flask import request

from ...services.auth import ratelimit
from .. import api_bp

logger = logging.getLogger("bcm.csp")

MAX_BYTES = 16 * 1024
PER_MINUTE = 30
_SECRET = re.compile(r"([?&#]token=)[^&#\s\"']*")
_FIELDS = {
    # report-uri name (application/csp-report) -> Reporting API name (application/reports+json)
    "document-uri": "documentURL",
    "effective-directive": "effectiveDirective",
    "blocked-uri": "blockedURL",
    "source-file": "sourceFile",
    "line-number": "lineNumber",
    "disposition": "disposition",
}


def _clean(value) -> str:
    return _SECRET.sub(r"\1[redacted]", str(value))[:300]


def _violations(payload) -> list[dict]:
    if isinstance(payload, dict) and isinstance(payload.get("csp-report"), dict):
        return [payload["csp-report"]]
    if isinstance(payload, list):
        return [
            item["body"]
            for item in payload[:20]
            if isinstance(item, dict)
            and item.get("type") == "csp-violation"
            and isinstance(item.get("body"), dict)
        ]
    return []


@api_bp.post("/csp-report")
def csp_report():
    if (request.content_length or 0) > MAX_BYTES or not ratelimit.hit(
        ratelimit.client_key("csp-ip"), PER_MINUTE
    ):
        return "", 204
    try:
        payload = json.loads(request.stream.read(MAX_BYTES) or b"null")
    except ValueError:
        return "", 204
    for report in _violations(payload):
        fields = {
            name: _clean(report.get(name, report.get(alias, ""))) for name, alias in _FIELDS.items()
        }
        logger.warning("CSP violation %s", json.dumps(fields, sort_keys=True))
    return "", 204
