"""English names for the screens of the template ver.23 labels that are Indonesian.

The BCP document follows the bank's Indonesian template, so BCP configuration keeps its labels
("Ketua", "Kondisi 1: ...", "Disiapkan oleh: Ketua RTF") and the Word and PDF print them. The app's
screens are English, as in SCCA ("Prepared by", "Reviewed by", "Approved by"), so they show these
names instead (D102). Only the template's own wording is translated: a label BCM changed in BCP
configuration is shown as BCM wrote it.
"""

from __future__ import annotations

ENGLISH = {
    # Crisis team roles (Lampiran 1-2).
    "Ketua": "Lead",
    "Ketua Alternatif": "Alternate lead",
    "Anggota": "Member",
    # Approval template steps.
    "Disiapkan oleh: Ketua RTF": "Prepared by RTF Lead",
    "Disiapkan oleh: Ketua IMT": "Prepared by IMT Lead",
    "Kaji ulang: Business Continuity Management Head": (
        "Reviewed by Business Continuity Management Head"
    ),
    "Kaji ulang: Digital Workplace DevOps & BCM Head": (
        "Reviewed by Digital Workplace DevOps & BCM Head"
    ),
    "Kaji ulang: Risk Control Unit Head": "Reviewed by Risk Control Unit Head",
    "Approval by: Head of terkait": "Approved by the related Head",
    # Workaround conditions (Bab 5).
    "Kondisi 1: Ruang kerja utama tidak dapat diakses": (
        "Condition 1: Main workplace cannot be accessed"
    ),
    "Kondisi 2: Gangguan Sistem dan Jaringan pada Unit Kerja": (
        "Condition 2: System and network disruption at the unit"
    ),
    "Kondisi 3: Ruang kerja utama dan sistem dapat diakses, namun terdapat Gangguan Kekurangan "
    "Karyawan": "Condition 3: Workplace and systems accessible, but a staff shortage",
    "Kondisi 4: Ruang kerja utama dan sistem dapat diakses, namun terdapat gangguan/bencana "
    "pandemik": "Condition 4: Workplace and systems accessible, but a pandemic",
    "Kondisi 5: Gangguan Layanan Diakibatkan oleh Serangan Keamanan Siber (Cyber Attack)": (
        "Condition 5: Service disruption caused by a cyber attack"
    ),
}


def english(text: str) -> str:
    """The screen name of a configuration label: its English name, or the label as written."""
    return ENGLISH.get(text, text)


def short(title: str) -> str:
    """A condition's tab name: the part before the colon ("Condition 1")."""
    name = english(title)
    return name.split(":")[0].strip() or name
