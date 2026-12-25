"""The kind of each feature when SOLIDWORKS ran in another language than English.

The feature list in the file (KeyWords) gives the kind of most features as a word in the language SOLIDWORKS ran in: a
fillet is "Fillet", "Redondeo" or "Verrundung".  The native records name their class, which is the same in every
language.  The first object of a class carries the name of the class right before its own name, so one feature of each
kind is enough to translate the word for all of them."""
from __future__ import annotations

import re

from .archive import read_classes

# class of the native record: the word that an English SOLIDWORKS writes
_ENGLISH = {
    "Chamfer_c": "Chamfer", "Fillet_c": "Fillet", "VarFillet_c": "VarFillet",
    "moAttribute_c": "Attribute", "moBaseBody_c": "Imported",
    "moBlend_c": "Loft", "moBossThin_c": "Extrusion", "moBoss_c": "Extrusion",
    "moCirPattern_c": "CirPattern", "moCombineBodies_c": "Combine",
    "moCosmeticThread_c": "Cosmetic Thread", "moCutThin_c": "Extrusion", "moCut_c": "Cut",
    "moDelFace_c": "DeleteFace", "moDerivedCosmeticThread_c": "Hole Thread", "moDome_c": "Dome", "moDraft_c": "Draft",
    "moExtruRefSurface_c": "Surface-Extrude", "moExtruThin_c": "Extrude-Thin", "moExtrusion_c": "Boss-Extrude",
    "moFillRefSurface_c": "Surface-Fill", "moFlatPattern_c": "Flat-Pattern", "moHelix_c": "Helix/Spiral",
    "moHoleWzd_c": "HoleWizard", "moICE_c": "Extrusion", "moLPattern_c": "LPattern",
    "moMBimport_c": "Multi_CAD_Imported", "moMirrorPattern_c": "Mirror",
    "moMirrorSolid_c": "Mirror", "moMoveCopyBody_c": "Body-Move/Copy", "moOffsetRefSurface_c": "Surface-Offset",
    "moOriginProfileFeature_c": "Origin", "moPLine_c": "Split Line", "moRefAxis_c": "Axis", "moRefPlane_c": "Plane",
    "moRefPoint_c": "3DPoint", "moRevCut_c": "Cut-Revolve", "moRevolution_c": "Revolve", "moRib_c": "Rib",
    "moScale_c": "Scale",
    "moSMBaseFlange_c": "Base-Flange", "moSheetMetal_c": "Sheet-Metal", "moShell_c": "Shell", "moSplit_c": "Split",
    "moSweepCut_c": "Cut-Sweep", "moSweepThread_c": "Thread", "moSweep_c": "Sweep", "moThicken_c": "Thicken",
}


def _token(value: str) -> str:
    return re.sub(r"\W+", "", value.casefold())


_KNOWN = {_token(word) for word in _ENGLISH.values()}


def to_english(raw: list[dict], names: list, payload: bytes) -> int:
    """Write the English word in feature["kind"] of raw for each kind whose class is known; how many were written.

    Nothing is changed in a file from an English SOLIDWORKS, which calls the kind of the origin "Origin". A word is
    left alone when it is English, when no feature with it stands behind a class name, or when two of them stand
    behind classes that have different words in English."""
    if any(feature["kind"] == "Origin" for feature in raw):
        return 0
    classes = {offset + 6 + len(name): name for offset, name in read_classes(payload) if name in _ENGLISH}
    records = {}
    for name in names:
        if name.object_id is not None:
            records.setdefault((name.object_id, name.value), []).append(name.offset)
    words: dict[str, set[str]] = {}
    for feature in raw:
        for offset in records.get((feature.get("source_id"), feature.get("name")), ()):
            if offset in classes:
                words.setdefault(feature["kind"], set()).add(_ENGLISH[classes[offset]])
    written = 0
    for feature in raw:
        found = words.get(feature["kind"], ())
        if len(found) == 1 and _token(feature["kind"]) not in _KNOWN:
            feature["kind"], = found
            written += 1
    return written
