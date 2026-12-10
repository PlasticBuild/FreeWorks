"""Expose primary precisions from the measured ISO drafting standard in FreeCAD."""

from hashlib import sha256
from pathlib import Path

import FreeCAD as App

from .drafting_standard import LENGTH, DraftingPrecision, author_standard, read_standard, update_standard

_SOURCE = "NativeDraftingStandardSource"
_DIGEST = "NativeDraftingStandardSHA256"
_AUTHORED = "NativeDraftingStandardAuthored"
_STANDARD = "ISO-MODIFIED"


def _read(path):
    with path.open("rb") as stream:
        return stream.read(LENGTH+1)


def open_document(path):
    source = Path(path).resolve()
    data = _read(source)
    return _make_document(source.stem, read_standard(data), {_SOURCE: str(source), _DIGEST: sha256(data).hexdigest()})


def new_document():
    return _make_document("ISO drafting standard", DraftingPrecision(2, 4), {_AUTHORED: "True"})


def _make_document(label, precision, metadata):
    doc = App.newDocument("DraftingStandard")
    try:
        doc.Label = label
        settings = doc.addObject("App::FeaturePython","DraftingSettings")
        settings.Label = _STANDARD
        settings.setEditorMode("Label",1)
        settings.addProperty("App::PropertyInteger","DiameterDecimals","Primary precision",
                             "Decimal places for diameter dimensions (0–8)")
        settings.addProperty("App::PropertyInteger","LinearDecimals","Primary precision",
                             "Decimal places for linear dimensions (0–8)")
        settings.DiameterDecimals = precision.diameter_decimals
        settings.LinearDecimals = precision.linear_decimals
        doc.Meta = {**doc.Meta, **metadata}
        doc.recompute()
        return doc
    except Exception:
        App.closeDocument(doc.Name)
        raise


def export_document(doc,target):
    settings = doc.getObject("DraftingSettings")
    if (settings is None or doc.Objects != [settings] or settings.TypeId != "App::FeaturePython" or
            settings.Label != _STANDARD or settings.ExpressionEngine):
        raise ValueError("Drafting Standard Save As requires the ISO-MODIFIED settings object")
    precision = {"diameter_decimals": settings.DiameterDecimals, "linear_decimals": settings.LinearDecimals}
    if doc.Meta.get(_AUTHORED) == "True":
        result = author_standard(**precision)
    else:
        source = Path(doc.Meta[_SOURCE])
        if source.suffix.casefold() != ".sldstd" or target.resolve() == source.resolve():
            raise ValueError("Save the drafting standard to a new .sldstd file")
        data = _read(source)
        if sha256(data).hexdigest() != doc.Meta.get(_DIGEST):
            raise ValueError("The original drafting standard changed since it opened")
        result = update_standard(data, **precision)
    with target.open("xb") as stream:
        stream.write(result)
