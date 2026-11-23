"""Versioned BIA location types and the shared web/workbook representation."""

import re

from . import lookups

DEFAULT_LABELS = {"work_from_home": "Work From Home", "hyspace": "Hyspace"}
_CODE = re.compile(r"\(([^()]+)\)\s*$")


def office_rows(places, cfg):
    """Pairs of selectable Excel label and display address (never an invented address)."""
    labels = cfg.OFFICE_LOCATION_LABELS
    physical = [(lookups.location_dict(row)["label"], row.address) for row in places]
    return [
        *physical,
        (labels["work_from_home"], "Not applicable"),
        (labels["hyspace"], "Site not specified"),
        *((f"{labels['hyspace']}: {name}", address) for name, address in physical),
    ]


def read_choice(raw, field, cfg):
    """Read a cell from either workbook format, preserving a generic Hyspace."""
    prefix = field.removesuffix("_location_id")
    result = {field: None, f"{prefix}_location_mode": None}
    if not raw:
        return result
    label = raw.strip()
    labels = cfg.OFFICE_LOCATION_LABELS
    aliases = {
        key: {value.casefold(), labels[key].casefold()} for key, value in DEFAULT_LABELS.items()
    }
    if label.casefold() in aliases["work_from_home"]:
        result[f"{prefix}_location_mode"] = "work_from_home"
        return result
    if label.casefold() in aliases["hyspace"]:
        result[f"{prefix}_location_mode"] = "hyspace"
        return result

    head, separator, site = label.partition(":")
    if separator and head.strip().casefold() in aliases["hyspace"]:
        result[f"{prefix}_location_mode"] = "hyspace"
        label = site.strip()
        if not label:
            raise ValueError("Select a Hyspace site or use the generic Hyspace option.")
    match = _CODE.search(label)
    code = match.group(1).strip() if match else None
    places = lookups.locations(code or label, limit=50)
    matches = [row for row in places if (row.code == code if code else row.name == label)]
    if len(matches) != 1:
        raise ValueError(f"Location '{label}' isn't unique in the office location list.")
    result[field] = matches[0].id
    return result
