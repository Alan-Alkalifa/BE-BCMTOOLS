"""`flask users fill-phones`: a dummy mobile for every user without a phone, copied onto the
draft BIAs' BCM Coordinator and Alternates."""

from app.extensions import db
from app.models import BiancaAlternate, BiancaAssessment
from app.services.admin.dummy_phones import dummy_phone
from tests.conftest import make_user

NO_PHONE = {"email": "no.phone@example.co.id", "name": "No Phone"}
MOBILE = {"email": "mobile@example.co.id", "name": "Has Mobile"}
OFFICE = {"email": "office@example.co.id", "name": "Has Office Phone"}


def _bia(status, coordinator, alternate):
    bia = BiancaAssessment(
        status=status,
        created_by_id=coordinator.id,
        bcm_coordinator_id=coordinator.id,
        bcm_coordinator=coordinator.display_name,
    )
    bia.alternates = [BiancaAlternate(seq=1, user_id=alternate.id, name=alternate.display_name)]
    db.session.add(bia)
    return bia


def test_fill_phones_gives_the_ones_without_a_phone_a_dummy_mobile(app):
    no_phone, mobile, office = make_user(NO_PHONE), make_user(MOBILE), make_user(OFFICE)
    mobile.mobile_phone = "0811-1"
    office.business_phones = ["021-555"]
    draft = _bia("draft", no_phone, no_phone)
    final = _bia("final", no_phone, no_phone)
    db.session.commit()

    result = app.test_cli_runner().invoke(args=["users", "fill-phones"])

    assert result.exit_code == 0, result.output
    assert no_phone.mobile_phone == dummy_phone(no_phone)
    assert mobile.mobile_phone == "0811-1" and office.mobile_phone is None
    assert "1 draft BIAs" in result.output
    assert draft.bcm_coordinator_phone == dummy_phone(no_phone)
    assert draft.alternates[0].phone == dummy_phone(no_phone)
    assert draft.bcm_alternate_phone == dummy_phone(no_phone)
    assert final.bcm_coordinator_phone is None and final.alternates[0].phone is None

    # Run again: nothing left to fill.
    again = app.test_cli_runner().invoke(args=["users", "fill-phones"])
    assert again.output.startswith("0 users")
