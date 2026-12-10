"""FreeWorks Open and depth-only native export for the measured circular forming tool."""

from hashlib import sha256
from math import isclose
from pathlib import Path
from struct import pack

from . import circular_emboss, emboss_writer


LOCK = "NativeFormingToolDesignSignature"
COMPUTED = {
    "AddSubShape", "AttacherEngine", "FullyConstrained", "InternalShape", "PreviewShape",
    "Shape", "Visibility",
}


def design_entries(doc):
    for obj in sorted(doc.Objects, key=lambda item: item.Name):
        yield (obj.Name, "TypeId", obj.TypeId.encode("utf-8"))
        omitted = COMPUTED
        if obj.Name == "BossExtrude1":
            omitted = COMPUTED | {"Length"}
        if obj.Name == "OrientationSketch":
            omitted = COMPUTED | {"Geometry", "Constraints"}
        for field in sorted(obj.PropertiesList):
            if field.startswith("_") or field in omitted:
                continue
            value = obj.getPropertyByName(field)
            if obj.getTypeIdOfProperty(field) == "App::PropertyPlacement":
                elements = value.toMatrix().A
                serialized = pack("<16d", *(float(round(x, 12) or 0) for x in elements))
            else:
                serialized = obj.dumpPropertyContent(field)
            yield (obj.Name, field, serialized)


def design_signature(doc):
    """Record editable properties whose loss would exceed the measured depth edit."""
    digest = sha256()
    for name, field, serialized in design_entries(doc):
        for value in (name.encode("utf-8"), field.encode("utf-8"), serialized):
            digest.update(pack("<I", len(value)) + value)
    return digest.hexdigest()


def open_document(path):
    source = circular_emboss.read(path)
    doc = circular_emboss.open_tool(path, measured=source)
    writable = source.source_hash in emboss_writer.SOURCES
    if writable:
        try:
            doc.Meta = {**doc.Meta, LOCK: design_signature(doc)}
        except Exception:
            import FreeCAD as App
            App.closeDocument(doc.Name)
            raise
    return doc, writable


def export_document(doc, path):
    source = circular_emboss.read(Path(doc.Meta["NativeLegacyFormingTool"]))
    require = circular_emboss.require
    require(source.source_hash in emboss_writer.SOURCES
            and doc.Meta.get("NativeFormingToolSHA256") == source.source_hash,
            "Native circular-emboss Save As needs the exact qualified source file")
    require(design_signature(doc) == doc.Meta.get(LOCK),
            "Native circular-emboss Save As supports emboss depth changes only")
    depth = doc.BossExtrude1.Length.Value
    require(4.75 <= depth <= 5.375, "Depth must be within 4.75–5.375 mm")
    geometry, = doc.OrientationSketch.Geometry
    expected_rim = emboss_writer.measures(depth / 1000)[1] * 1000
    require(doc.OrientationSketch.FullyConstrained and len(doc.OrientationSketch.Constraints) == 2
            and geometry.TypeId == "Part::GeomCircle" and geometry.Center.Length < 1e-9
            and isclose(geometry.Radius, expected_rim, abs_tol=1e-8),
            "The locating sketch must remain linked to the circular emboss rim")
    circular_emboss.validate_shape(
        doc.CutExtrude1.Shape,
        circular_emboss.analytic_shape(source.diameter / 2, depth, source.inside, source.outside),
    )
    from swfiles.sw2fc import xt
    emboss_writer.write(source.source, path, Path(xt.__file__), depth)
