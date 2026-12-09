"""BCP > Manage: the lampiran images (Lampiran 8-10 and 15, Rencana 5)."""

from io import BytesIO

from app.extensions import db
from app.models import BcpAttachment, BcpPlan
from tests.bcp.factories import PNG
from tests.bcp.test_template_sections import BASE, plan  # noqa: F401 (fixture)


def upload(client, plan_id, purpose, data, name="peta.png"):
    return client.post(
        f"{BASE}/{plan_id}/images/{purpose}",
        data={"file": (BytesIO(data), name)},
        content_type="multipart/form-data",
    )


def _images(plan_id):
    return [
        row.purpose
        for row in db.session.scalars(
            db.select(BcpAttachment).where(BcpAttachment.plan_id == plan_id)
        )
    ]


def test_upload_view_and_remove_an_image(plan):  # noqa: F811
    client, body = plan
    saved = upload(client, body["id"], "alt_site_map", PNG)
    assert saved.status_code == 200, saved.json
    assert saved.json["images"]["alt_site_map"]["filename"] == "peta.png"
    assert saved.json["revision"] == body["revision"]
    shown = client.get(f"{BASE}/{body['id']}/images/alt_site_map")
    assert shown.status_code == 200 and shown.mimetype == "image/png" and shown.data == PNG
    replaced = upload(client, body["id"], "alt_site_map", PNG, name="baru.png").json
    assert replaced["images"]["alt_site_map"]["filename"] == "baru.png"
    assert _images(body["id"]).count("alt_site_map") == 1
    removed = client.delete(f"{BASE}/{body['id']}/images/alt_site_map")
    assert removed.status_code == 200 and "alt_site_map" not in removed.json["images"]
    assert client.get(f"{BASE}/{body['id']}/images/alt_site_map").status_code == 404
    assert upload(client, body["id"], "selfie", PNG).status_code == 404


def test_fake_or_large_image_is_rejected(plan):  # noqa: F811
    client, body = plan
    fake = upload(client, body["id"], "alt_layout", b"not an image at all")
    assert fake.status_code == 422
    assert fake.json["details"]["file"] == "Upload a PNG or JPEG image."
    large = upload(client, body["id"], "alt_layout", PNG + b"\0" * (5 * 1024 * 1024))
    assert large.status_code == 422
    assert large.json["details"]["file"] == "The image is larger than 5 MB."
    assert _images(body["id"]) == []


def test_images_need_a_draft(plan):  # noqa: F811
    client, body = plan
    row = db.session.get(BcpPlan, body["id"])
    row.status = "in_approval"
    db.session.commit()
    assert upload(client, body["id"], "alt_site_map", PNG).status_code == 403


def test_required_images_leave_the_missing_list(plan):  # noqa: F811
    client, body = plan
    for purpose in ("alt_site_map", "alt_layout", "assembly_main"):
        body = upload(client, body["id"], purpose, PNG).json
    assert not any("Upload" in item for item in body["missing"]["locations"])


def test_the_map_of_the_main_location_is_optional(plan):  # noqa: F811
    client, body = plan
    saved = upload(client, body["id"], "main_site_map", PNG)
    assert saved.status_code == 200, saved.json
    assert saved.json["images"]["main_site_map"]["filename"] == "peta.png"
    # Uploading it does not change what Submit asks for: it was never required.
    assert saved.json["missing"]["locations"] == body["missing"]["locations"]
