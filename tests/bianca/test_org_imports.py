"""Organization structure: HR and LDAP unit lists, their preview and confirmation."""

from datetime import date

from app.extensions import db
from app.models import OrganizationImport, OrganizationImportUnit


def test_an_import_keeps_its_file_and_units(app):
    imp = OrganizationImport(
        source="hr",
        file_name="units.xlsx",
        file=b"\x00original bytes\xff",
        effective_date=date(2026, 12, 1),
        reference="SK-DIR/2026/030",
    )
    imp.units = [
        OrganizationImportUnit(line=3, directorate="Bank", sub_directorate="Ops", org_group="Net"),
        OrganizationImportUnit(line=2, directorate="Bank", code="BNK"),
    ]
    db.session.add(imp)
    db.session.commit()
    db.session.expire_all()

    saved = db.session.get(OrganizationImport, imp.id)
    assert saved.file == b"\x00original bytes\xff"
    assert saved.status == "preview"
    assert [unit.line for unit in saved.units] == [2, 3]
    assert saved.units[0].sub_directorate == ""
    assert saved.units[0].code == "BNK"
