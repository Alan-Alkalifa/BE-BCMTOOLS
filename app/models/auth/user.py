from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, deferred, mapped_column, relationship

from ...extensions import db

AUTH_PROVIDERS = ("local", "ldap")


class User(db.Model):
    """A BCM Tools account. Signs in with `username` (the email address, lowercase) and a
    password checked by its `auth_provider`. Roles come from `user_roles`, never from LDAP."""

    __tablename__ = "users"
    # NIP: unique when set (the HR import matches on it).
    __table_args__ = (UniqueConstraint("employee_id", name="uq_users_employee_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(255), unique=True)
    password_hash: Mapped[str | None] = mapped_column(String(255))
    auth_provider: Mapped[str] = mapped_column(String(16), default="local", server_default="local")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    failed_login_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    locked_until: Mapped[datetime | None] = mapped_column(DateTime)
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime)
    permissions_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")

    user_principal_name: Mapped[str | None] = mapped_column(String(255), index=True)
    email: Mapped[str | None] = mapped_column(String(255), index=True)
    display_name: Mapped[str | None] = mapped_column(String(255))
    given_name: Mapped[str | None] = mapped_column(String(255))
    surname: Mapped[str | None] = mapped_column(String(255))
    job_title: Mapped[str | None] = mapped_column(String(255))
    department: Mapped[str | None] = mapped_column(String(255))
    company_name: Mapped[str | None] = mapped_column(String(255))
    office_location: Mapped[str | None] = mapped_column(String(255))
    employee_id: Mapped[str | None] = mapped_column(String(64))
    mobile_phone: Mapped[str | None] = mapped_column(String(64))
    business_phones: Mapped[list | None] = mapped_column(JSON)
    preferred_language: Mapped[str | None] = mapped_column(String(32))
    # HR organization (the HR employee file now, LDAP later): NIP is `employee_id`, Job Name
    # `job_title`, Location `office_location`, Department `department`.
    directorate: Mapped[str | None] = mapped_column(String(255), index=True)
    sub_directorate: Mapped[str | None] = mapped_column(String(255))
    org_group: Mapped[str | None] = mapped_column(String(255))
    division: Mapped[str | None] = mapped_column(String(255), index=True)
    org_level: Mapped[str | None] = mapped_column(String(16), index=True)
    city: Mapped[str | None] = mapped_column(String(128))
    province: Mapped[str | None] = mapped_column(String(128))
    # Kecamatan. An optional HR column: empty until the HR file has it.
    district: Mapped[str | None] = mapped_column(String(128))
    # The direct supervisor (DS): as the HR file gives it, and linked when that NIP is a user.
    supervisor_nip: Mapped[str | None] = mapped_column(String(64))
    supervisor_name: Mapped[str | None] = mapped_column(String(255))
    supervisor_email: Mapped[str | None] = mapped_column(String(255))
    supervisor_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", name="fk_users_supervisor", ondelete="SET NULL")
    )
    photo: Mapped[bytes | None] = deferred(
        mapped_column(LargeBinary().with_variant(mysql.MEDIUMBLOB(), "mysql"))
    )
    photo_content_type: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime)

    roles = relationship(
        "Role",
        secondary="user_roles",
        primaryjoin="User.id == UserRole.user_id",
        secondaryjoin="Role.id == UserRole.role_id",
        order_by="Role.name",
        lazy="selectin",
        viewonly=True,
    )

    supervisor = relationship("User", remote_side=[id], foreign_keys=[supervisor_id])

    @property
    def name(self) -> str:
        return self.display_name or self.email or self.username
