"""BCP screens show English names for the template's Indonesian labels (D102), while the BCP
document keeps the template's wording."""

from app.services.bcp import ui_names
from tests.bcp.test_template_sections import plan  # noqa: F401 (fixture)


def test_the_template_labels_have_english_names_for_the_screens():
    assert ui_names.english("Ketua") == "Lead"
    assert ui_names.english("Ketua Alternatif") == "Alternate lead"
    assert ui_names.english("Disiapkan oleh: Ketua RTF") == "Prepared by RTF Lead"
    assert ui_names.short("Kondisi 1: Ruang kerja utama tidak dapat diakses") == "Condition 1"


def test_a_label_bcm_wrote_in_the_configuration_is_shown_as_written():
    assert ui_names.english("Kaji ulang: Head of Treasury") == "Kaji ulang: Head of Treasury"
    assert ui_names.short("Kondisi 6: Banjir") == "Kondisi 6"


def test_the_plan_gives_each_label_its_screen_name_and_keeps_the_template_title(plan):  # noqa: F811
    _, body = plan
    lead = next(role for role in body["crisis_roles"]["imt"] if role["code"] == "lead")
    assert (lead["label"], lead["ui_label"]) == ("Ketua", "Lead")
    step = next(step for step in body["steps"] if step["code"] == "rtf_lead")
    assert (step["title"], step["ui_title"]) == (
        "Disiapkan oleh: Ketua RTF",
        "Prepared by RTF Lead",
    )
    k1 = next(c for c in body["conditions"] if c["code"] == "k1_main_site")
    assert k1["title"].startswith("Kondisi 1:")
    assert k1["ui_title"] == "Condition 1: Main workplace cannot be accessed"
