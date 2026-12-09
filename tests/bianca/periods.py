"""One BIA a Group a period (app/services/bianca/period.py): a test that needs another BIA of
the same Group moves the earlier one into last year's period, as if it were made then."""

from app.extensions import db
from app.models import BiancaAssessment


def made_last_year(*ids: int) -> None:
    for bia_id in ids:
        row = db.session.get(BiancaAssessment, bia_id)
        made = row.created_at
        row.created_at = made.replace(year=made.year - 1, day=min(made.day, 28))
    db.session.commit()
