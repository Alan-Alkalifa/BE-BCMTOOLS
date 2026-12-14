"""BCM Tools accounts: sign-in checks, lockout, passwords, reset links and admin changes.

The ID is the user's email address, stored lowercase in `username`. Passwords are checked by
the user's `auth_provider`: `local` (Argon2id hash here) now, `ldap` once the LDAP API
integration exists. Roles always come from BCM Tools.
"""

from __future__ import annotations

import hashlib
import secrets as token_bytes
import string
from datetime import UTC, datetime, timedelta
from html import escape
from typing import NoReturn

from flask import current_app
from sqlalchemy import Select

from ...errors import ValidationFailed
from ...extensions import db
from ...models import PasswordHistory, PasswordResetToken, RaLocation, User
from ..admin import audit, mail, rbac
from . import passwords, ratelimit

MAX_FAILED_LOGINS = 5
LOCK_MINUTES = 15
RESET_MINUTES = 30
INVITE_HOURS = 72

PROFILE_FIELDS = (
    "display_name",
    "given_name",
    "surname",
    "job_title",
    "department",
    "company_name",
    "office_location",
    "employee_id",
    "mobile_phone",
    "preferred_language",
    # HR organization (users.py > HR_FIELDS for the import's columns)
    "directorate",
    "sub_directorate",
    "org_group",
    "division",
    "org_level",
    "city",
    "province",
    "district",
    "supervisor_nip",
    "supervisor_name",
    "supervisor_email",
)


class LoginError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message

    # A new instance per failure: a shared, re-raised instance keeps growing its __traceback__,
    # whose frames hold the plaintext password, and is mutated by concurrent requests.
    @classmethod
    def invalid(cls) -> LoginError:
        return cls("invalid_credentials", "Invalid ID or password.")

    @classmethod
    def locked(cls) -> LoginError:
        return cls(
            "locked",
            f"Too many failed attempts. Try again in {LOCK_MINUTES} minutes or ask an "
            "administrator to unlock your account.",
        )


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def normalize(username: str) -> str:
    return username.strip().lower()


def get(user_id: int | None) -> User | None:
    return db.session.get(User, user_id) if user_id is not None else None


def get_by_username(username: str) -> User | None:
    return db.session.scalars(db.select(User).filter_by(username=normalize(username))).first()


def find_account(username: str) -> User | None:
    """The account whose ID is exactly `username` (normalized), for sign-in and reset requests.

    MySQL's default collation (utf8mb4_0900_ai_ci) also matches accented spellings: `álan@…`
    finds `alan@…`. Rate limits and the unknown-ID lock are keyed on the typed text, so each
    spelling would get its own limits on one account, and a spelling sharing a real account's
    lock would tell that the account exists. Only the exact ID counts as that account.
    """
    name = normalize(username)
    user = get_by_username(name)
    return user if user is not None and user.username == name else None


# The user search's filters (query parameter and users column) and, for each, the name of its
# list of values in GET /api/users/filter-options.
SEARCH_FILTERS = {
    "directorate": "directorates",
    "sub_directorate": "sub_directorates",
    "org_group": "groups",
    "province": "provinces",
    "city": "cities",
    "district": "districts",
}


def _matching(
    query: Select,
    permission: str | None,
    levels: list[str] | None,
    filters: dict[str, str] | None,
) -> Select:
    """`query` narrowed to the active users with `permission`, at one of `levels`, whose
    columns equal every one of `filters` (keys of SEARCH_FILTERS)."""
    query = query.where(User.is_active.is_(True))
    if permission:
        query = query.where(User.id.in_(rbac.users_with(permission)))
    if levels:
        query = query.where(User.org_level.in_(levels))
    for name, value in (filters or {}).items():
        if name in SEARCH_FILTERS and value:
            query = query.where(getattr(User, name) == value)
    return query


def _containing(query: Select, term: str) -> Select:
    """`query` narrowed to the users whose name, email, ID, NIP, department or division has
    `term`."""
    if not term:
        return query
    like = f"%{term}%"
    return query.where(
        User.display_name.ilike(like)
        | User.email.ilike(like)
        | User.department.ilike(like)
        | User.username.ilike(like)
        | User.employee_id.ilike(like)
        | User.division.ilike(like)
    )


def search(
    term: str,
    permission: str | None = None,
    limit: int = 20,
    levels: list[str] | None = None,
    filters: dict[str, str] | None = None,
) -> list[User]:
    """The first `limit` active users, by name, for the pickers."""
    query = _containing(_matching(db.select(User), permission, levels, filters), term)
    return list(db.session.scalars(query.order_by(User.display_name, User.id).limit(limit)))


def search_total(
    term: str,
    permission: str | None = None,
    levels: list[str] | None = None,
    filters: dict[str, str] | None = None,
) -> int:
    """How many users `search` matches before its limit."""
    query = db.select(db.func.count(User.id))
    query = _containing(_matching(query, permission, levels, filters), term)
    return db.session.scalar(query) or 0


def filter_options(
    permission: str | None = None,
    levels: list[str] | None = None,
    filters: dict[str, str] | None = None,
) -> dict[str, list[str]]:
    """The values each search filter can take, as stored: for one filter, those of the users who
    match every *other* picked filter, so each list narrows to what still finds someone. One
    query per filter."""
    options = {}
    for name, plural in SEARCH_FILTERS.items():
        column = getattr(User, name)
        others = {key: value for key, value in (filters or {}).items() if key != name}
        query = _matching(db.select(column), permission, levels, others)
        values = db.session.scalars(query.where(column.is_not(None)).distinct())
        options[plural] = sorted(
            (value for value in values if value and value.strip()), key=str.casefold
        )
    return options


def is_locked(user: User) -> bool:
    return user.locked_until is not None and user.locked_until > _now()


# --- sign-in -----------------------------------------------------------------------------


# Verified against when the ID is unknown, so a wrong ID costs the same Argon2 time as a wrong
# password and the response time doesn't tell whether an account exists.
_DUMMY_HASH = passwords.hash_password(token_bytes.token_urlsafe(24))


# An unknown ID's failures are counted like a real account's failed_login_count (kept, not a
# short window), and MAX_FAILED_LOGINS of them lock it for LOCK_MINUTES, so the answers over
# time are the same as for a real account.
GHOST_COUNT_SECONDS = 30 * 24 * 3600


def _check_password(user: User, password: str) -> bool:
    if user.auth_provider == "ldap":
        # The LDAP API integration plugs in here; until then LDAP users cannot sign in. The
        # dummy check keeps the timing the same as a local account's.
        passwords.verify(_DUMMY_HASH, password)
        return False
    return passwords.verify(user.password_hash, password)


def masked_id(text: str) -> str:
    """What the audit log keeps of an ID that is no account: people sometimes type their
    password in the ID field, so only the shape of an email address is kept."""
    local, at, domain = text.partition("@")
    if at and local and "." in domain and " " not in text:
        return f"{local[0]}***@{domain}"[:255]
    return "[not an account]"


def _ghost_failure(name: str) -> NoReturn:
    """Count a failed sign-in for an unknown or inactive ID; raise as a real account would."""
    if ratelimit.is_set(f"ghost-lock:{name}"):
        raise LoginError.locked()
    if ratelimit.incr(f"ghost-fail:{name}", GHOST_COUNT_SECONDS) >= MAX_FAILED_LOGINS:
        ratelimit.clear(f"ghost-fail:{name}")
        ratelimit.flag(f"ghost-lock:{name}", LOCK_MINUTES * 60)
    raise LoginError.invalid()


def authenticate(username: str, password: str) -> User:
    """The signed-in user, or LoginError. Counts failures and locks after MAX_FAILED_LOGINS."""
    user = find_account(username) if username else None
    if user is None or not user.is_active:
        # Same work and same answers as a real account: the Argon2 check, and "locked" after
        # MAX_FAILED_LOGINS failures, so neither tells whether the ID exists.
        passwords.verify(_DUMMY_HASH, password)
        name = normalize(username or "")
        audit.record(
            "auth.login_failed",
            user,
            username=None if user else masked_id(name),
            detail={"reason": "inactive" if user else "unknown"},
        )
        db.session.commit()
        _ghost_failure(name)
    if is_locked(user):
        passwords.verify(_DUMMY_HASH, password)
        audit.record("auth.login_locked", user)
        db.session.commit()
        raise LoginError.locked()
    if not _check_password(user, password):
        attempt = _count_failure(user)
        detail = {"attempt": attempt}
        if attempt >= MAX_FAILED_LOGINS:
            _lock(user)
            audit.record("auth.locked", user, detail=detail)
        else:
            audit.record("auth.login_failed", user, detail=detail)
        db.session.commit()
        raise LoginError.invalid()
    if _locked_meanwhile(user):
        # Another request locked the account while this one checked the password.
        audit.record("auth.login_locked", user)
        db.session.commit()
        raise LoginError.locked()
    user.failed_login_count = 0
    user.locked_until = None
    user.last_login_at = _now()
    audit.record("auth.login", user)
    db.session.commit()
    return user


def _count_failure(user: User) -> int:
    """Add one failed sign-in in the database and return the new count.

    An UPDATE … SET n = n + 1, not `user.failed_login_count += 1`: the ORM writes back the value
    it read before the Argon2 check, so parallel wrong guesses each wrote the same count and the
    account never reached MAX_FAILED_LOGINS. The UPDATE also holds the row until commit, so the
    count read back here is this request's own.
    """
    db.session.execute(
        db.update(User)
        .where(User.id == user.id)
        .values(failed_login_count=User.failed_login_count + 1)
        .execution_options(synchronize_session=False)
    )
    count = db.session.scalar(db.select(User.failed_login_count).where(User.id == user.id))
    user.failed_login_count = count or 0
    return user.failed_login_count


def _lock(user: User) -> None:
    db.session.execute(
        db.update(User)
        .where(User.id == user.id)
        .values(locked_until=_now() + timedelta(minutes=LOCK_MINUTES), failed_login_count=0)
        .execution_options(synchronize_session=False)
    )
    db.session.expire(user, ["locked_until", "failed_login_count"])


def _locked_meanwhile(user: User) -> bool:
    """The lock as committed now (a locking read, not this transaction's first snapshot)."""
    locked_until = db.session.scalar(
        db.select(User.locked_until).where(User.id == user.id).with_for_update()
    )
    return locked_until is not None and locked_until > _now()


# --- passwords ---------------------------------------------------------------------------


def set_password(user: User, password: str, *, temporary: bool = False) -> None:
    """Check the policy and the last passwords, then store the new hash. A temporary password
    (set by an admin) must be changed at the next sign-in."""
    if problem := passwords.policy_problem(password):
        raise ValidationFailed({"password": problem})
    recent = db.session.scalars(
        db.select(PasswordHistory)
        .where(PasswordHistory.user_id == user.id)
        .order_by(PasswordHistory.id.desc())
        .limit(passwords.HISTORY)
    ).all()
    if any(passwords.verify(row.password_hash, password) for row in recent):
        raise ValidationFailed(
            {"password": f"Choose a password you haven't used in your last {passwords.HISTORY}."}
        )
    user.password_hash = passwords.hash_password(password)
    user.password_changed_at = _now()
    user.must_change_password = temporary
    user.failed_login_count = 0
    user.locked_until = None
    db.session.add(PasswordHistory(user_id=user.id, password_hash=user.password_hash))
    _expire_links(user)


def _expire_links(user: User) -> None:
    """Unused reset and invitation links stop working once a new password is set."""
    db.session.execute(
        db.update(PasswordResetToken)
        .where(PasswordResetToken.user_id == user.id, PasswordResetToken.used_at.is_(None))
        .values(used_at=_now())
    )


def change_password(user: User, current: str, new: str) -> None:
    if not passwords.verify(user.password_hash, current):
        raise ValidationFailed({"current_password": "This is not your current password."})
    if current == new:
        raise ValidationFailed({"password": "Choose a different password."})
    set_password(user, new)
    audit.record("auth.password_changed", user)
    db.session.commit()


def temporary_password() -> str:
    alphabet = string.ascii_letters + string.digits
    while True:
        value = "".join(token_bytes.choice(alphabet) for _ in range(16))
        if passwords.policy_problem(value) is None:
            return value


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _issue_token(user: User, minutes: int) -> str:
    token = token_bytes.token_urlsafe(32)
    db.session.add(
        PasswordResetToken(
            user_id=user.id,
            token_hash=_hash_token(token),
            expires_at=_now() + timedelta(minutes=minutes),
        )
    )
    db.session.flush()
    return token


def send_password_link(user: User, *, invite: bool = False) -> bool:
    """Email a single-use set-password link: an invitation (72 hours) or a reset (30 min)."""
    minutes = INVITE_HOURS * 60 if invite else RESET_MINUTES
    token = _issue_token(user, minutes)
    db.session.commit()
    # The token goes in the fragment (#), which browsers never send to a server: it stays out
    # of Vercel's and nginx's request logs. The page also still reads ?token= (older links).
    link = f"{current_app.config['PUBLIC_BASE_URL']}/reset-password#token={token}"
    if invite:
        title, intro, label = (
            "Your BCM Tools account",
            "An administrator created a BCM Tools account for you. Sign in with your email "
            "address after you set a password. The link works once, for 72 hours.",
            "Set my password",
        )
    else:
        title, intro, label = (
            "Reset your BCM Tools password",
            "Someone asked to reset the password for this account. The link works once, for "
            f"{RESET_MINUTES} minutes. If it wasn't you, ignore this email.",
            "Reset my password",
        )
    # body_html is trusted markup: the ID is escaped (the email pattern allows < > " ').
    body = mail.layout(
        title, f"<p>{intro}</p><p><b>ID:</b> {escape(user.username)}</p>", link, label
    )
    return mail.send([user.email or user.username], title, body, related=user)


def request_reset(username: str, *, client: tuple[str | None, str | None] | None = None) -> None:
    """Send a reset link when the ID belongs to an active local user. Same outcome otherwise.

    `client` is the requester's (ip, user agent) when this runs after the request has closed.
    """
    user = find_account(username) if username else None
    audit.record(
        "auth.reset_requested",
        user,
        username=None if user else masked_id(normalize(username)),
        client=client,
    )
    db.session.commit()
    if user is not None and user.is_active and user.auth_provider == "local":
        send_password_link(user)


def reset_with_token(token: str, password: str) -> User:
    row = db.session.scalars(
        db.select(PasswordResetToken).filter_by(token_hash=_hash_token(token or ""))
    ).first()
    expired = ValidationFailed(
        {"token": "This link has expired or was already used. Ask for a new one."}
    )
    if row is None or row.used_at is not None or row.expires_at < _now() or not row.user.is_active:
        raise expired
    # Claimed with a conditional UPDATE: of two requests carrying the same link at once, only
    # one finds it unused (the row stays locked until commit; a failed password check rolls the
    # claim back).
    claimed = db.session.execute(
        db.update(PasswordResetToken)
        .where(PasswordResetToken.id == row.id, PasswordResetToken.used_at.is_(None))
        .values(used_at=_now())
        .execution_options(synchronize_session=False)
    )
    if claimed.rowcount != 1:  # type: ignore[attr-defined]
        raise expired
    set_password(row.user, password)
    row.used_at = _now()
    audit.record("auth.reset_done", row.user)
    db.session.commit()
    return row.user


# --- admin -------------------------------------------------------------------------------

# Holding it means managing every user and every role (the Administrator).
ROLES_MANAGE = "admin.roles.manage"
NOT_YOURS = "Only an Administrator can change this: the user holds permissions you don't."


def _codes(roles) -> set[str]:
    return {permission.code for role in roles for permission in role.permissions}


def _actor_codes(actor: User | None) -> set[str] | None:
    """What `actor` may hand out or manage; None = everything (CLI, or an Administrator)."""
    if actor is None:
        return None
    codes = set(rbac.permission_codes(actor))
    return None if ROLES_MANAGE in codes else codes


def can_manage(actor: User | None, user: User) -> bool:
    """`actor` may change `user`'s ID, password or status only when `user` holds no permission
    the actor lacks: someone who manages users can't take over an Administrator's account."""
    allowed = _actor_codes(actor)
    return allowed is None or _codes(user.roles) <= allowed


def _check_manage(actor: User | None, user: User, field: str) -> None:
    if not can_manage(actor, user):
        raise ValidationFailed({field: NOT_YOURS})


def _check_grant(actor: User | None, before: set[int], role_ids: list[int]) -> None:
    """Roles given or taken away must hold only permissions the actor has."""
    allowed = _actor_codes(actor)
    changed = before ^ set(role_ids)
    if allowed is None or not changed:
        return
    from ...models import Role

    roles = db.session.scalars(db.select(Role).where(Role.id.in_(changed))).all()
    if _codes(roles) - allowed:
        raise ValidationFailed(
            {"role_ids": "You can only give or remove roles whose permissions you hold yourself."}
        )


def _check_unique(username: str, user: User | None = None) -> None:
    other = get_by_username(username)
    if other is not None and other is not user:
        raise ValidationFailed({"email": "A user with this email already exists."})


def create(
    data: dict, role_ids: list[int], actor: User | None, password: str | None
) -> tuple[User, bool]:
    """A new local user. With `password` it is a temporary one to change at first sign-in;
    without, the user gets an invitation email. Returns (user, invitation sent)."""
    email = normalize(data["email"])
    _check_unique(email)
    user = User(
        username=email,
        email=email,
        auth_provider="local",
        is_active=data.get("is_active", True),
        must_change_password=True,
        **{field: data.get(field) for field in PROFILE_FIELDS},
    )
    _check_nip(user)
    db.session.add(user)
    db.session.flush()
    link_supervisor(user)
    if password:
        set_password(user, password, temporary=True)
    _check_grant(actor, set(), role_ids)
    rbac.set_user_roles(user, role_ids, actor)
    audit.record(
        "admin.user_created", actor, target=user, detail={"email": email, "roles": role_ids}
    )
    db.session.commit()
    sent = False if password else send_password_link(user, invite=True)
    return user, sent


def update(user: User, data: dict, role_ids: list[int] | None, actor: User | None) -> User:
    changes = {}
    if "is_active" in data and data["is_active"] != user.is_active:
        _check_manage(actor, user, "is_active")
    if "email" in data and data["email"]:
        email = normalize(data["email"])
        if email != user.username:
            _check_manage(actor, user, "email")
            _check_unique(email, user)
            changes["email"] = [user.username, email]
            user.username = user.email = email
    for field in (*PROFILE_FIELDS, "is_active"):
        if field in data and getattr(user, field) != data[field]:
            changes[field] = [getattr(user, field), data[field]]
            setattr(user, field, data[field])
    if actor is not None and user.id == actor.id and user.is_active is False:
        raise ValidationFailed({"is_active": "You can't deactivate your own account."})
    if "employee_id" in changes:
        _check_nip(user)
    if {"supervisor_nip", "supervisor_email"} & set(changes):
        link_supervisor(user)
    if role_ids is not None:
        before = sorted(role.id for role in user.roles)
        if before != sorted(set(role_ids)):
            _check_grant(actor, set(before), role_ids)
            _keep_an_administrator(user, role_ids)
            rbac.set_user_roles(user, role_ids, actor)
            changes["roles"] = [before, sorted(set(role_ids))]
    if "is_active" in changes:
        rbac.bump([user.id])
    if changes:
        audit.record("admin.user_updated", actor, target=user, detail=changes)
    db.session.commit()
    return user


def _check_nip(user: User) -> None:
    """NIP (employee_id) is unique when set; blank is no NIP."""
    nip = (user.employee_id or "").strip() or None
    user.employee_id = nip
    if nip is None:
        return
    other = db.session.scalars(db.select(User).filter_by(employee_id=nip)).first()
    if other is not None and other is not user:
        raise ValidationFailed({"employee_id": f"NIP {nip} already belongs to {other.name}."})


def find_supervisor(user: User) -> User | None:
    """The user whose NIP is this user's DS NIP, else whose email is the DS email."""
    found = None
    if user.supervisor_nip:
        found = db.session.scalars(
            db.select(User).filter_by(employee_id=user.supervisor_nip.strip())
        ).first()
    if found is None and user.supervisor_email:
        found = get_by_username(user.supervisor_email)
    return found if found is not user else None


def link_supervisor(user: User) -> None:
    supervisor = find_supervisor(user)
    user.supervisor_id = supervisor.id if supervisor else None


def _keep_an_administrator(user: User, role_ids: list[int]) -> None:
    from ...models import Role

    admin = db.session.scalars(db.select(Role).filter_by(code=rbac.ADMINISTRATOR)).first()
    if admin is None or admin not in user.roles or admin.id in role_ids:
        return
    others = db.session.scalar(
        db.select(db.func.count())
        .select_from(User)
        .where(
            User.id != user.id,
            User.is_active.is_(True),
            User.id.in_(rbac.users_with("admin.roles.manage")),
        )
    )
    if not others:
        raise ValidationFailed({"role_ids": "Keep at least one active Administrator."})


def unlock(user: User, actor: User | None) -> None:
    # Like a new password: clearing an Administrator's lock is for an Administrator.
    _check_manage(actor, user, "user")
    user.locked_until = None
    user.failed_login_count = 0
    audit.record("admin.user_unlocked", actor, target=user)
    db.session.commit()


def admin_reset(user: User, actor: User | None, password: str | None) -> bool:
    """Set a temporary password, or (without one) email a reset link. True if an email went."""
    _check_manage(actor, user, "password")
    if password:
        set_password(user, password, temporary=True)
        audit.record("admin.password_set", actor, target=user)
        db.session.commit()
        return False
    audit.record("admin.password_link_sent", actor, target=user)
    db.session.commit()
    return send_password_link(user, invite=user.password_hash is None)


def bootstrap_admin(email: str, name: str | None = None) -> tuple[User, str | None]:
    """Make sure `email` is an active Administrator. A new account gets a temporary password,
    returned once, to change at first sign-in."""
    from ...models import Role

    rbac.sync()
    admin_role = db.session.scalars(db.select(Role).filter_by(code=rbac.ADMINISTRATOR)).one()
    user = get_by_username(email)
    password = None
    changed = False
    if user is None:
        user = User(username=normalize(email), email=normalize(email), display_name=name or email)
        db.session.add(user)
        db.session.flush()
        password = temporary_password()
        set_password(user, password, temporary=True)
        changed = True
    if not user.is_active:
        user.is_active = changed = True
    if admin_role not in user.roles:
        rbac.set_user_roles(user, [*(role.id for role in user.roles), admin_role.id], None)
        changed = True
    if changed:
        audit.record("admin.bootstrap", None, target=user, username=user.username)
    db.session.commit()
    return user, password


# Administration > Users: a user's Location is a building's name.
OFFICE_BUILDINGS_LIMIT = 50


def office_buildings(term: str = "", limit: int = OFFICE_BUILDINGS_LIMIT) -> list[dict]:
    """The buildings and branches in service (RA HO and RA Branch) a user's Location can name,
    searched by name or code (wildcards in `term` are taken literally): head office buildings
    first, then branches, by name. The Sites app matches users to buildings by the name kept in
    `office_location`."""
    query = db.select(RaLocation.id, RaLocation.code, RaLocation.name, RaLocation.kind).where(
        RaLocation.in_service, RaLocation.deleted_at.is_(None)
    )
    if term := term.strip()[:100]:
        query = query.where(
            RaLocation.name.icontains(term, autoescape=True)
            | RaLocation.code.icontains(term, autoescape=True)
        )
    rows = db.session.execute(
        query.order_by(RaLocation.kind.desc(), RaLocation.name, RaLocation.id).limit(limit)
    )
    return [{"id": row.id, "code": row.code, "name": row.name, "kind": row.kind} for row in rows]
