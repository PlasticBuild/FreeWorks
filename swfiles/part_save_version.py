# SPDX-License-Identifier: LGPL-2.1-or-later
"""Plan and verify standalone SOLIDWORKS part save versions."""

from os.path import lexists
from pathlib import Path
from struct import error as StructError
from xml.etree.ElementTree import ParseError, fromstring

from .sldtree.container import read_streams


SETTING = "SolidWorksPartSaveYear"
_PREFERENCES = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
_CHOICES = (("Keep source version", "source"), ("2024", "2024"),
            ("2023 (experimental)", "2023"), ("2022 (experimental)", "2022"))
_EARLIER_TARGETS = {"2023": 16000, "2022": 15000}
_PART_2024 = 17000
_FEATURES = "swXmlContents/Features"
_NS = "{http://www.solidworks.com/sw2003/schema}"
_MAX_FILE_SIZE = 512 * 1024 * 1024
_MAX_MANIFEST_SIZE = 16 * 1024 * 1024
_RELEASE_YEAR = {
    8000: 2015, 9000: 2016, 10000: 2017, 11000: 2018, 12000: 2019, 13000: 2020,
    14000: 2021, 15000: 2022, 16000: 2023, 17000: 2024, 18000: 2025, 19000: 2026,
}


def choices():
    return list(_CHOICES)


def _parameters():
    import FreeCAD as App

    return App.ParamGet(_PREFERENCES)


def default_choice():
    selected = _parameters().GetString(SETTING, "source")
    return selected if any(selected == value for _, value in _CHOICES) else "source"


def set_default_choice(value):
    if not any(value == choice for _, choice in _CHOICES):
        raise ValueError(f"Unknown SOLIDWORKS part Save As setting {value!r}.")
    _parameters().SetString(SETTING, value)


def read_format(path):
    """Read the exact Features XML current-format declaration from a local part."""
    path = Path(path)
    if not path.is_file() or path.stat().st_size > _MAX_FILE_SIZE:
        raise ValueError("Expected a local SOLIDWORKS part within the supported file size.")
    with path.open("rb") as file:
        data = file.read(_MAX_FILE_SIZE + 1)
    if len(data) > _MAX_FILE_SIZE:
        raise ValueError("The SOLIDWORKS part exceeds the supported file size.")
    try:
        _, streams = read_streams(data)
    except (StructError, RecursionError) as exc:
        raise ValueError("Malformed SOLIDWORKS part container.") from exc
    return format_from_streams(streams)


def format_from_streams(streams):
    xml = streams.get(_FEATURES)
    if not xml or len(xml) > _MAX_MANIFEST_SIZE:
        raise ValueError("Missing or oversized SOLIDWORKS Features manifest.")
    try:
        decoded = xml.rstrip(b"\x00").decode("utf-8-sig")
        if "<!DOCTYPE" in decoded or "<!ENTITY" in decoded:
            raise ValueError("SOLIDWORKS Features manifest contains an unsupported XML declaration.")
        root = fromstring(decoded)
    except (ParseError, UnicodeError) as exc:
        raise ValueError("Invalid SOLIDWORKS Features manifest.") from exc
    declared = root.get("swVersion", "")
    if (root.tag != _NS + "swSolidWorks" or not 1 <= len(declared) <= 6 or not declared.isascii()
            or not declared.isdecimal() or declared.startswith("0")):
        raise ValueError("Missing or invalid SOLIDWORKS part version declaration.")
    files = root.findall(f"./{_NS}swHeader/{_NS}swFile")
    if len(files) != 1 or files[0].get("swDocType") != "PART":
        raise ValueError("The SOLIDWORKS manifest does not identify one part document.")
    return int(declared)


def format_name(version):
    year = _RELEASE_YEAR.get(version)
    return f"SOLIDWORKS {year}" if year is not None else f"SOLIDWORKS format {version}"


def _read_for(path, role):
    try:
        return read_format(path)
    except (OSError, ValueError) as exc:
        raise ValueError(f"Could not verify the {role} SOLIDWORKS part version at {path}. {exc}") from exc


def _source_format(doc):
    if doc.Meta.get("FreeWorksSourceKind") != "sldprt":
        return None
    source = doc.Meta.get("FreeWorksSource")
    if not source:
        raise ValueError("The native part source location is unavailable. Save your edits as FCStd.")
    return _read_for(source, "source")


def _can_author_earlier(doc, release):
    from . import native_fresh_cut, native_fresh_cylinder, native_fresh_patterned, native_loft_year_author
    from . import native_three_section_loft_author

    return any(codec.can_author(doc, release)
               for codec in (native_fresh_cylinder, native_fresh_cut, native_fresh_patterned, native_loft_year_author,
                             native_three_section_loft_author))


def choices_for(doc, *, translate=str):
    """Offer explicit years only for supported document types and source formats."""
    try:
        version = _source_format(doc)
    except ValueError:
        return [(translate("Keep source version (%s)") % translate("source version unavailable"), "source")]
    choices = [(translate(label), key) for label, key in _CHOICES]
    if version is None:
        return [row for row in choices if row[1] not in _EARLIER_TARGETS
                or _can_author_earlier(doc, _EARLIER_TARGETS[row[1]])]
    keep = (translate("Keep source version (%s)") % format_name(version), "source")
    if version != _PART_2024:
        return [keep]
    from . import native_loft_year_convert

    supported = choices[1:] if native_loft_year_convert.can_convert(doc, _EARLIER_TARGETS["2023"]) else choices[1:2]
    return [keep, *supported]


def validate_destination(target, expected):
    """Refuse to replace a destination whose existing release differs or cannot be read."""
    if lexists(target):
        actual = _read_for(target, "existing destination")
        if actual != expected:
            raise ValueError(f"The destination is {format_name(actual)}. Choose a new path for {format_name(expected)}.")


def plan(doc, target, choice=None):
    """Resolve the requested part version before the layout-specific writer runs."""
    choice = "source" if choice is None else choice
    if choice not in ("source", "2024", *_EARLIER_TARGETS):
        raise ValueError(f"Standalone Save As to SOLIDWORKS {choice} is unavailable. Choose a listed save version.")

    source_version = _source_format(doc)
    target_version = _EARLIER_TARGETS.get(choice, _PART_2024)
    if choice in _EARLIER_TARGETS:
        from . import native_loft_year_convert

        eligible = (_can_author_earlier(doc, target_version) if source_version is None else
                    source_version == _PART_2024 and native_loft_year_convert.can_convert(doc, target_version))
        if not eligible:
            raise ValueError(f"Explicit {choice} export requires a supported new part or 2024 Loft model. "
                             "Choose Keep source version for other imported SOLIDWORKS parts.")
    if choice == "2024" and source_version not in (None, _PART_2024):
        raise ValueError(f"Standalone conversion from {format_name(source_version)} to SOLIDWORKS 2024 is unavailable. "
                         "Choose Keep source version or save your edits as FCStd.")
    expected = source_version if choice == "source" and source_version is not None else target_version
    validate_destination(target, expected)
    return expected


def validate(staged_path, expected):
    actual = _read_for(staged_path, "staged output")
    if actual != expected:
        raise ValueError(f"This editable layout produced {format_name(actual)}, while Save As requires "
                         f"{format_name(expected)}. Choose Keep source version when supported or save your edits as FCStd.")
