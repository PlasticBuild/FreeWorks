"""Private native Save As for the measured formed-sheet recipient depth edit."""

from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from .editable_forming_recipient import CircularForm
from .native_formed_recipient_records import link_mode, near, read, rewrite
from .native_forming_recipient import require
from .native_forming_tool_path import validate_path


MARKER = "FreeWorksNativeFormedRecipient"
SOURCE_PIN = "FreeWorksNativeFormedRecipientSource"
TREE_PIN = "forming_recipient_source_pin"
MAX_SOURCE = 2 ** 20


def remembered(doc):
    return doc.Meta.get(MARKER) == "1"


def remember(doc, tree):
    doc.Meta = {**doc.Meta, MARKER: "1", SOURCE_PIN: tree[TREE_PIN]}


def _source_bytes(source):
    with source.open("rb") as stream:
        data = stream.read(MAX_SOURCE + 1)
    require(0 < len(data) <= MAX_SOURCE, "Unsupported native recipient source size")
    return data


def _state(doc, record):
    body, = (obj for obj in doc.Objects if obj.TypeId == "PartDesign::Body")
    form = body.Tip
    require(form is not None and isinstance(form.Proxy, CircularForm), "Keep the original editable circular form")
    flange = form.BaseFeature
    require(flange is not None and flange.TypeId == "PartDesign::Pad" and flange.Profile,
            "Keep the original editable Base Flange")
    sketch = flange.Profile[0]
    require(sketch is not None and sketch.TypeId == "Sketcher::SketchObject", "Keep the original recipient sketch")
    features = (sketch, flange, form)
    origin = body.Origin
    model = [obj for obj in doc.Objects if obj not in [origin, *origin.OriginFeatures]]
    require(model == [body, *features] and list(body.Group) == list(features) and
            all(obj.Placement.isIdentity() and not obj.ExpressionEngine for obj in (body, *features)) and
            not any("Invalid" in obj.State for obj in features),
            "Keep the native recipient feature tree and placements unchanged")
    require(tuple((obj.Name, obj.Label, obj.NativeFeatureId) for obj in features) == (
        ("RecipientSketch", record.sketch, record.sketch_id),
        ("BaseFlange", record.flange, record.flange_id),
        ("CircularEmboss", record.form, record.form_id),
    ), "The native formed-sheet feature identities changed")
    require(sketch.GeometryCount == sketch.ConstraintCount == 4 and sketch.solve() == 0,
            "Keep the reconstructed rectangle constraints unchanged")
    for index, (line, point) in enumerate(zip(sketch.Geometry, record.outline, strict=True)):
        following = (index + 1) % 4
        constraint = sketch.Constraints[index]
        require(line.TypeId == "Part::GeomLineSegment" and not sketch.getConstruction(index) and
                all(near(value, expected) for value, expected in zip(line.StartPoint, point, strict=True)) and
                all(near(value, expected) for value, expected in zip(line.EndPoint, record.outline[following], strict=True)) and
                (constraint.Type, constraint.First, constraint.FirstPos, constraint.Second, constraint.SecondPos) ==
                ("Coincident", index, 2, following, 1), "Keep the original base-flange rectangle")
    require(flange.Type == "Length" and flange.Reversed and not flange.Midplane and
            near(flange.Length.Value, record.thickness) and form.EmbeddedToolSource == record.tool_path and
            all(near(value.Value, expected) for value, expected in (
                (form.ToolDiameter, record.diameter), (form.InnerFillet, record.inside), (form.OuterFillet, record.outside),
            )), "This native Save As supports the circular forming depth only")
    require(not body.Shape.isNull() and body.Shape.isValid() and body.Shape.isClosed() and
            len(body.Shape.Solids) == 1 and len(body.Shape.Faces) == 12,
            "The editable formed sheet must still be one valid twelve-face solid")
    return body, form.FormingDepth.Value


def _exists(path):
    try:
        path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def _adjacent(directory, name):
    matches = [entry for entry in directory.iterdir() if entry.name.casefold() == name.casefold()]
    require(len(matches) <= 1, f"More than one nearby forming tool matches {name}")
    if matches:
        require(matches[0].is_file(), f"The forming-tool name is already occupied at {matches[0]}")
        return matches[0]
    return None


def source_tool(tool_path, source):
    style, leaf = validate_path(tool_path)
    if style == "absolute" and os.name == "nt" and _exists(Path(tool_path)):
        reference = Path(tool_path)
        require(reference.is_file(), "The recorded forming-tool location does not contain a file")
        return reference
    return _adjacent(source.parent, leaf)


def _commit(staged_part, target, staged_tool):
    if staged_tool is None:
        os.link(staged_part, target)
        return

    existing = _adjacent(target.parent, staged_tool.name)
    published_tool = target.with_name(staged_tool.name) if existing is None else existing
    require(existing is None or published_tool.name == staged_tool.name,
            f"A differently named forming tool already exists at {published_tool}")
    data = _source_bytes(staged_tool)
    require(existing is None or _source_bytes(published_tool) == data,
            f"A different forming tool already exists at {published_tool}. Choose another folder.")
    if existing is None:
        os.link(staged_tool, published_tool)
    try:
        require(_adjacent(target.parent, staged_tool.name) == published_tool and _source_bytes(published_tool) == data,
                "The destination forming tool changed while saving")
        os.link(staged_part, target)
    except (OSError, ValueError):
        if existing is None and _exists(published_tool) and published_tool.samefile(staged_tool):
            published_tool.unlink()
        raise


def publish(doc, target, same_solid):
    """Write the native part and a qualified sibling tool after validating both."""
    target = Path(target)
    require(remembered(doc) and doc.Meta.get("FreeWorksTree") == "tree" and
            doc.Meta.get("FreeWorksSourceKind") == "sldprt", "Open a qualified native formed sheet first")
    require(target.suffix.casefold() == ".sldprt" and not os.path.lexists(target),
            "Choose a fresh .SLDPRT filename for this formed-sheet trial")
    source = Path(doc.Meta["FreeWorksSource"]).resolve()
    try:
        data = _source_bytes(source)
        require(sha256(data).hexdigest() == doc.Meta.get(SOURCE_PIN), "The native formed-sheet source changed after Open")
        record = read(data)
        body, depth = _state(doc, record)
        _, leaf = validate_path(record.tool_path)
        linked = link_mode(data) == "linked"
        tool = source_tool(record.tool_path, source) if linked else None
        require(not linked or tool is not None, f"Locate the linked forming tool {leaf} before saving the native pair.")
        tool_bytes = None
        if tool is not None:
            from . import native_emboss_companion
            from .sw2fc import xt

            tool_bytes = _source_bytes(tool)
            require(near(native_emboss_companion.read_depth_mm(tool_bytes), record.depth),
                    "The forming tool depth differs from the part. Refresh the model before saving.")
            companion, _ = native_emboss_companion.rewrite(tool_bytes, depth, xt)
        encoded, _, verified, _ = rewrite(data, depth, tool_leaf=leaf if tool is not None else None)
        require(near(verified.depth, depth), "The stored forming depth differs from the live model")
        with TemporaryDirectory(prefix="freeworks-formed-recipient-", dir=target.parent) as folder:
            staging = Path(folder) / target.name
            with staging.open("xb") as stream:
                stream.write(encoded)
            require(same_solid(body, staging), "The emitted native body differs from the live formed sheet")
            require(_source_bytes(source) == data, "The native formed-sheet source changed while saving")
            staged_tool = None
            if tool is not None:
                require(source_tool(record.tool_path, source) == tool and _source_bytes(tool) == tool_bytes,
                        "The original forming tool changed while saving")
                staged_tool = staging.with_name(leaf)
                with staged_tool.open("xb") as stream:
                    stream.write(companion)
            _commit(staging, target, staged_tool)
    except OSError as exc:
        raise ValueError(f"Cannot save the formed-sheet trial file. {exc}") from exc
