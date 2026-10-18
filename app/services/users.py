import logging
from datetime import UTC, datetime

import httpx

from ..extensions import db
from ..graph import GraphClient
from ..models import User

logger = logging.getLogger(__name__)

PROFILE_FIELDS = [
    "id",
    "displayName",
    "givenName",
    "surname",
    "mail",
    "userPrincipalName",
    "jobTitle",
    "department",
    "companyName",
    "officeLocation",
    "employeeId",
    "mobilePhone",
    "businessPhones",
    "preferredLanguage",
    "city",
    "state",
    "country",
    "streetAddress",
    "postalCode",
    "usageLocation",
    "employeeType",
    "employeeHireDate",
    "accountEnabled",
]


KEEP_PHOTO = object()


def fetch_profile(access_token: str) -> dict:
    try:
        with GraphClient(access_token) as graph:
            return graph.get_me(PROFILE_FIELDS)
    except httpx.HTTPError as error:
        logger.warning("Could not read the Graph profile at sign-in: %s", error)
        return {}


def fetch_photo(access_token: str):
    """(bytes, content type), None if the user has no photo, or KEEP_PHOTO if Graph failed."""
    try:
        with GraphClient(access_token) as graph:
            return graph.get_my_photo()
    except httpx.HTTPError as error:
        logger.warning("Could not read the Graph photo at sign-in: %s", error)
        return KEEP_PHOTO


def get_by_oid(entra_oid: str) -> User | None:
    return db.session.execute(db.select(User).filter_by(entra_oid=entra_oid)).scalar_one_or_none()


def upsert_from_sign_in(claims: dict, profile: dict, photo=KEEP_PHOTO) -> User:
    user = get_by_oid(claims["oid"]) or User(entra_oid=claims["oid"])

    user.tenant_id = claims.get("tid")
    user.user_principal_name = profile.get("userPrincipalName") or claims.get("preferred_username")
    user.email = profile.get("mail") or claims.get("email") or user.user_principal_name
    user.display_name = profile.get("displayName") or claims.get("name")
    user.given_name = profile.get("givenName")
    user.surname = profile.get("surname")
    user.job_title = profile.get("jobTitle")
    user.department = profile.get("department")
    user.company_name = profile.get("companyName")
    user.office_location = profile.get("officeLocation")
    user.employee_id = profile.get("employeeId")
    user.mobile_phone = profile.get("mobilePhone")
    user.business_phones = profile.get("businessPhones")
    user.preferred_language = profile.get("preferredLanguage")
    user.roles = claims.get("roles", [])
    if profile:
        user.graph_profile = {k: v for k, v in profile.items() if not k.startswith("@odata")}
    if photo is not KEEP_PHOTO:
        user.photo, user.photo_content_type = photo or (None, None)
    user.last_login_at = datetime.now(UTC).replace(tzinfo=None)

    db.session.add(user)
    db.session.commit()
    return user
