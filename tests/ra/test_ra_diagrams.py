"""RA configuration > Team diagrams: the recovery team structure and call tree charts, per
kind. The HO workbook's pictures by default; BCM replaces one with a PNG or JPEG in a draft
version and can go back. Everyone with the Location module sees the published ones; an RA's Excel
and PDF downloads use its own version's."""

import io
import struct
import zipfile
import zlib

import pytest
from lxml import etree
from pypdf import PdfReader

from app.extensions import db
from app.models import AuditEvent, RaAssessment, RaVersionDiagram
from app.services.ra import diagrams
from app.services.ra.formula import active_version
from tests.conftest import ALAN, RINA
from tests.ra.test_ra_config import BCM_ADMIN, VERSIONS, draft, publish
from tests.ra.test_ra_reports import griya, ra, render  # noqa: F401 (fixtures)
from tests.ra.test_ra_signoff import as_user

BASE = "/api/admin/ra-config/diagrams"
IMAGE = "/api/ra/diagrams"
XDR = "{http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


def png(width: int, height: int) -> bytes:
    """A real (tiny, solid) PNG of that size."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    raw = b"".join(b"\x00" + b"\x80\x20\x20" * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def jpeg_header(width: int, height: int) -> bytes:
    """The start of a JPEG: SOI, an APP0 segment and a baseline frame header."""
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, height, width, 1) + b"\x01\x11\x00"
    return b"\xff\xd8" + app0 + sof + b"\xff\xd9"


def chart_url(version, diagram):
    return f"{VERSIONS}/{version['code']}/diagrams/{diagram}?kind={version['kind']}"


def upload(client, version, diagram, data, filename="chart.png"):
    return client.put(
        chart_url(version, diagram),
        data={"file": (io.BytesIO(data), filename)},
        content_type="multipart/form-data",
    )


@pytest.fixture
def admin(ra):  # noqa: F811
    return as_user(ra, ALAN, BCM_ADMIN)


def test_image_size_reads_png_and_jpeg_headers():
    assert diagrams.image_size(png(30, 20)) == ("image/png", 30, 20)
    assert diagrams.image_size(jpeg_header(640, 480)) == ("image/jpeg", 640, 480)
    assert diagrams.image_size(b"GIF89a....") is None
    assert diagrams.image_size(b"<svg xmlns='http://www.w3.org/2000/svg'/>") is None


def test_the_workbook_pictures_are_shown_by_default(admin):
    items = admin.get(f"{BASE}?kind=head_office").json["items"]
    assert [(row["diagram"], row["label"], row["custom"]) for row in items] == [
        ("recovery_team", "Recovery team structure", False),
        ("call_tree", "Location call tree", False),
    ]
    assert (items[0]["width"], items[0]["height"]) == (1070, 739)
    assert (items[1]["width"], items[1]["height"]) == (1470, 1042)

    response = admin.get(f"{IMAGE}/recovery_team?kind=branch")
    assert response.status_code == 200
    assert response.mimetype == "image/png"
    assert response.data == (diagrams.DEFAULTS / "recovery_team.png").read_bytes()
    assert "no-cache" in response.headers["Cache-Control"]
    again = admin.get(
        f"{IMAGE}/recovery_team?kind=branch", headers={"If-None-Match": response.headers["ETag"]}
    )
    assert again.status_code == 304
    assert admin.get(f"{IMAGE}/org_chart").status_code == 404
    assert admin.get(f"{IMAGE}/call_tree?kind=shop").status_code == 422


def test_bcm_replaces_a_chart_per_kind_and_goes_back(admin):
    chart = png(400, 200)
    version = draft(admin, "branch")
    response = upload(admin, version, "call_tree", chart, filename="charts/tree.png")
    assert response.status_code == 200, response.json
    assert response.json["custom"] is True
    assert response.json["filename"] == "tree.png"
    assert (response.json["width"], response.json["height"]) == (400, 200)
    assert response.json["updated_by"] == ALAN["name"]

    # Only the draft changed: the pages show it once it is published.
    drawn = f"{IMAGE}/call_tree?kind=branch&version={version['code']}"
    assert admin.get(drawn).data == chart
    assert admin.get(f"{IMAGE}/call_tree?kind=branch").data != chart
    # Replacing again keeps one row.
    upload(admin, version, "call_tree", jpeg_header(800, 600), filename="tree.jpg")
    assert db.session.query(RaVersionDiagram).count() == 1
    assert admin.get(drawn).mimetype == "image/jpeg"
    changes = admin.get(f"{VERSIONS}/{version['code']}/diff?kind=branch").json["changes"]
    changes = [row for row in changes if row["part"] != "Version"]
    assert [(row["part"], row["item"], row["from"]) for row in changes] == [
        ("Team diagrams", "Location call tree", "The workbook's picture")
    ]

    reset = admin.delete(chart_url(version, "call_tree"))
    assert reset.status_code == 200 and reset.json["custom"] is False
    assert db.session.query(RaVersionDiagram).count() == 0
    upload(admin, version, "call_tree", chart)
    publish(admin, version)
    assert admin.get(f"{IMAGE}/call_tree?kind=branch").data == chart
    assert admin.get(f"{IMAGE}/call_tree?kind=head_office").data != chart
    listed = admin.get(f"{BASE}?kind=branch").json["items"]
    assert [row["custom"] for row in listed] == [False, True]
    # The published version is read-only, and so are the former routes.
    assert upload(admin, version, "call_tree", chart).status_code == 409
    assert admin.delete(f"{BASE}/call_tree?kind=branch").status_code == 409
    parts = [
        row.detail.get("part")
        for row in db.session.query(AuditEvent).filter_by(event="ra.config_changed")
    ]
    assert parts == ["diagrams"] * 4


def test_only_png_or_jpeg_of_5_mb_or_less(admin):
    version = draft(admin)

    def error(data, filename="x.png"):
        response = upload(admin, version, "recovery_team", data, filename=filename)
        assert response.status_code == 422
        return response.json["details"]["file"]

    assert error(b"<svg/>", "x.svg") == "Use a PNG or JPEG image."
    assert error(b"GIF89a" + b"\0" * 20, "x.gif") == "Use a PNG or JPEG image."
    assert error(png(2, 2) + b"\0" * diagrams.MAX_BYTES) == "Use an image of 5 MB or less."
    no_file = admin.put(
        chart_url(version, "recovery_team"), data={}, content_type="multipart/form-data"
    )
    assert no_file.json["details"]["file"] == "Choose an image."
    assert upload(admin, version, "org_chart", png(2, 2)).status_code == 404


def test_permissions(ra):  # noqa: F811
    # Anyone with the Location module sees the charts; RA configuration rights change them.
    version = draft(as_user(ra, ALAN, BCM_ADMIN))
    as_user(ra, RINA, ("viewer",))
    assert ra.get(f"{IMAGE}/recovery_team").status_code == 200
    assert ra.get(BASE).status_code == 403
    assert upload(ra, version, "recovery_team", png(2, 2)).status_code == 403
    # A draft's chart is only shown to those who read RA configuration.
    drawn = f"{IMAGE}/recovery_team?kind=head_office&version={version['code']}"
    assert ra.get(drawn).status_code == 404
    as_user(ra, RINA, ("bcm_management",))
    assert ra.get(BASE).status_code == 200
    assert ra.get(drawn).status_code == 200
    assert upload(ra, version, "recovery_team", png(2, 2)).status_code == 403
    assert ra.delete(chart_url(version, "recovery_team")).status_code == 403
    assert ra.delete(f"{BASE}/recovery_team").status_code == 403
    as_user(ra, RINA, ())
    assert ra.get(f"{IMAGE}/recovery_team").status_code == 403


def _drawing_of(archive: zipfile.ZipFile, sheet_name: str):
    """(drawing XML, {rel id: media path}) of a sheet."""
    workbook = etree.fromstring(archive.read("xl/workbook.xml"))
    rels = etree.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    rid = next(
        sheet.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
        for sheet in workbook.iter("{*}sheet")
        if sheet.get("name") == sheet_name
    )
    sheet = "xl/" + next(rel.get("Target") for rel in rels if rel.get("Id") == rid)
    sheet_rels = etree.fromstring(archive.read(sheet.replace("sheets/", "sheets/_rels/") + ".rels"))
    drawing = "xl/drawings/" + next(
        rel.get("Target").rsplit("/", 1)[-1]
        for rel in sheet_rels
        if rel.get("Type").endswith("/drawing")
    )
    media = etree.fromstring(
        archive.read(drawing.replace("drawings/", "drawings/_rels/") + ".rels")
    )
    return etree.fromstring(archive.read(drawing)), {
        rel.get("Id"): "xl/media/" + rel.get("Target").rsplit("/", 1)[-1] for rel in media
    }


def test_downloads_use_the_uploaded_chart(griya):  # noqa: F811
    client, assessment, _occupants = griya
    workbook_png = (diagrams.DEFAULTS / "recovery_team.png").read_bytes()
    # The workbook's own pictures by default.
    with zipfile.ZipFile(io.BytesIO(render(assessment["id"], "xlsx").data)) as archive:
        drawing, media = _drawing_of(archive, "LCP-Recovery Team Structure")
        assert archive.read(next(iter(media.values()))) == workbook_png
        assert drawing.find(f"{XDR}twoCellAnchor") is not None

    as_user(client, ALAN, BCM_ADMIN)
    chart = png(300, 600)  # tall: fitted into the workbook's box by its height
    version = draft(client)
    assert upload(client, version, "recovery_team", chart).status_code == 200
    publish(client, version)
    # The RA keeps the charts of its own version, not the newly published one's.
    with zipfile.ZipFile(io.BytesIO(render(assessment["id"], "xlsx").data)) as archive:
        _drawing, media = _drawing_of(archive, "LCP-Recovery Team Structure")
        assert archive.read(next(iter(media.values()))) == workbook_png
    row = db.session.get(RaAssessment, assessment["id"])
    row.formula_version = active_version("head_office")  # as an RA made on the new version
    db.session.commit()
    content = render(assessment["id"], "xlsx").data
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        drawing, media = _drawing_of(archive, "LCP-Recovery Team Structure")
        anchor = drawing.find(f"{XDR}oneCellAnchor")
        assert anchor is not None and drawing.find(f"{XDR}twoCellAnchor") is None
        embed = anchor.find(f".//{A}blip").get(
            "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"
        )
        assert archive.read(media[embed]) == chart
        ext = anchor.find(f"{XDR}ext")
        cx, cy = int(ext.get("cx")), int(ext.get("cy"))
        assert cy == 3716842 and abs(cx / cy - 0.5) < 0.001  # the box's height, half as wide
        # The call tree keeps the workbook's picture; nothing points at a missing part.
        _tree, tree_media = _drawing_of(archive, "LCP-Call Tree")
        assert all(path in archive.namelist() for path in tree_media.values())
        assert workbook_png not in [archive.read(name) for name in archive.namelist()]
        types = archive.read("[Content_Types].xml").decode()
        assert 'Extension="png"' in types

    reader = PdfReader(io.BytesIO(render(assessment["id"], "pdf").data))
    sizes = {
        (image.image.width, image.image.height) for page in reader.pages for image in page.images
    }
    assert (300, 600) in sizes  # the uploaded recovery team chart
    assert (1470, 1042) in sizes  # the workbook's call tree
