"""Expose measured SOLIDWORKS Motion favorites through the FreeWorks document route."""

from hashlib import sha256
from pathlib import Path

import FreeCAD as App

from .motion_favorite import author_linear_damper, linear_damper_constant, parse_favorite, write_linear_damper


SOURCE = "NativeMotionFavoriteSource"
DIGEST = "NativeMotionFavoriteSHA256"
AUTHORED = "NativeMotionFavoriteAuthored"
EXTENSION = ".sldmtnfvt"
GROUP = "Motion favorite"
LIMIT = 1024 * 1024


def _read(path):
    with path.open("rb") as stream:
        raw = stream.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("The Motion favorite exceeds its supported size")
    return raw


def _source_properties(favorite):
    fields = [f"{name.value} = {value.value}" for name, value in favorite.fields]
    properties = [
        ("App::PropertyString", "FavoriteType", favorite.kind.value, "Original Motion element type"),
        ("App::PropertyString", "SourceSummary", favorite.summary.value, "Summary stored in the source favorite"),
        ("App::PropertyStringList", "NativeFields", fields, "Named values stored in the source favorite"),
    ]
    if favorite.interpolation:
        samples = [f"{x:.17g}, {y:.17g}" for x, y in favorite.interpolation]
        properties.append(("App::PropertyStringList", "InterpolationSamples", samples,
                           "Original ordered sample pairs"))
    return properties


def open_document(path):
    source = Path(path).resolve()
    raw = _read(source)
    favorite = parse_favorite(raw)
    coefficient = linear_damper_constant(favorite)[0] if favorite.kind.value == "Linear Damper" else None
    return _make_document(source.stem, favorite.title.value, coefficient, _source_properties(favorite),
                          {SOURCE: str(source), DIGEST: sha256(raw).hexdigest()})


def new_document():
    fields = [
        ("App::PropertyString", "FavoriteType", "Linear Damper", "Native Motion element type"),
        ("App::PropertyInteger", "NonLinearExponent", 2, "Exponent of the measured F = cv² layout"),
    ]
    return _make_document("Linear Damper Favorite", "LinearDamper", 100.0, fields, {AUTHORED: "True"})


def _make_document(label, title, coefficient, fields, metadata):
    doc = App.newDocument("NativeMotionFavorite")
    try:
        doc.Label = label
        item = doc.addObject("App::FeaturePython", "MotionFavorite")
        item.Label = title
        if SOURCE in metadata:
            item.setEditorMode("Label", 1)
        for type_id, name, value, description in fields:
            item.addProperty(type_id, name, GROUP, description)
            setattr(item, name, value)
            item.setEditorMode(name, 1)
        if coefficient is not None:
            item.addProperty("App::PropertyFloat", "DampingConstant", GROUP,
                             "Damping coefficient in the favorite's N/(mm/s) display units")
            item.DampingConstant = float(coefficient)
        doc.Meta = {**doc.Meta, **metadata}
        doc.recompute()
        return doc
    except Exception:
        App.closeDocument(doc.Name)
        raise


def _document_item(doc):
    item = doc.getObject("MotionFavorite")
    if (item is None or doc.Objects != [item] or item.TypeId != "App::FeaturePython"
            or item.ExpressionEngine or item.Proxy is not None):
        raise ValueError("Motion Favorite Save As requires the original document object")
    return item


def _edit_source(doc, item, target):
    source = Path(doc.Meta[SOURCE])
    if source.suffix.casefold() != EXTENSION or target.resolve() == source.resolve():
        raise ValueError("Save the Motion favorite as a new .sldmtnfvt file")
    raw = _read(source)
    if sha256(raw).hexdigest() != doc.Meta.get(DIGEST):
        raise ValueError("The original Motion favorite changed since it opened")
    favorite = parse_favorite(raw)
    if item.Label != favorite.title.value:
        raise ValueError("Motion Favorite Save As requires the original document object")
    if any(getattr(item, name, None) != value for _, name, value, _ in _source_properties(favorite)):
        raise ValueError("Save As preserves the original Motion favorite fields and samples")
    return write_linear_damper(raw, item.DampingConstant) if favorite.kind.value == "Linear Damper" else raw


def export_document(doc, target):
    if target.suffix.casefold() != EXTENSION:
        raise ValueError("Save the Motion favorite as a new .sldmtnfvt file")
    item = _document_item(doc)
    if doc.Meta.get(AUTHORED) == "True":
        if item.FavoriteType != "Linear Damper" or item.NonLinearExponent != 2:
            raise ValueError("New Motion favorites support the measured Linear Damper with exponent 2")
        data = author_linear_damper(item.Label, item.DampingConstant)
    else:
        data = _edit_source(doc, item, target)
    created = False
    try:
        with target.open("xb") as stream:
            created = True
            stream.write(data)
    except OSError:
        if created:
            target.unlink(missing_ok=True)
        raise
