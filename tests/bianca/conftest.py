import pytest


@pytest.fixture(autouse=True)
def _mtd_master(request):
    """The MTD master, seeded with the workbook's lists, for every test that has an app."""
    if "app" not in request.fixturenames:
        return
    request.getfixturevalue("app")
    from app.extensions import db
    from app.services.bianca import mtd

    mtd.seed_defaults()
    db.session.commit()
