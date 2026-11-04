"""The application master: one row per application, whether or not it has an SCCA.

SCCA links every assessment and every upstream/downstream application to a row here. A final
SCCA writes its final characteristics (category, RTO, RPO) back to the row
(services/admin/applications.py), so the next SCCA and the interdependencies of other SCCAs
start from them.
"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ...extensions import db


class Application(db.Model):
    __tablename__ = "applications"
    __table_args__ = (UniqueConstraint("application_code", name="uq_applications_code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    application_code: Mapped[str] = mapped_column(String(32))
    application_name: Mapped[str] = mapped_column(String(255), index=True)
    # System criticality category (SCC); empty until the first final SCCA or an admin sets it.
    category: Mapped[str | None] = mapped_column(String(32), index=True)
    rto_hours: Mapped[str | None] = mapped_column(String(8))
    # RPO code (LDB / LST / NA), as in the SCCA configuration's RPO list.
    rpo: Mapped[str | None] = mapped_column(String(8))
    description: Mapped[str | None] = mapped_column(Text)
    # The application owner's Directorate, taken when an SCCA becomes final; BCM can edit it.
    # Access scope rules open an application to the users of its directorate.
    directorate: Mapped[str | None] = mapped_column(String(255), index=True)
    # Inactive applications can't be picked for a new SCCA or an interdependency. A new
    # application stays inactive until its first SCCA is final.
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    # The final SCCA that last wrote the category, RTO and RPO.
    final_assessment_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "scca_assessments.id",
            name="fk_applications_final_assessment",
            ondelete="SET NULL",
            use_alter=True,
        )
    )
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    final_assessment = relationship("SccaAssessment", foreign_keys=[final_assessment_id])
    created_by = relationship("User", foreign_keys=[created_by_id])
    updated_by = relationship("User", foreign_keys=[updated_by_id])
