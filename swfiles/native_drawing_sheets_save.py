# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save verified view and linked part edits through native Drawing Save As."""

from dataclasses import dataclass
from hashlib import sha256
import json
from math import isclose
from pathlib import Path

from . import native_drawing, native_drawing_sheets as sheets
from .sldtree import read_tree
from .sldtree.container import read_streams


@dataclass(frozen=True)
class LinkedPart:
    body: object
    path: Path
    data: bytes
    original: tuple[float, float]
    updated: tuple[float, float]

    @property
    def changed(self):
        return any(not _near(a, b) for a, b in zip(self.original, self.updated, strict=True))


def _near(a, b):
    return isclose(a, b, rel_tol=0, abs_tol=1e-8)


def _position(obj):
    return obj.X.Value, obj.Y.Value


def _same_position(obj, expected):
    return all(_near(a, b) for a, b in zip(_position(obj), expected, strict=True))


def _source_dimensions(model):
    native = read_tree(str(model))
    sheets._require(native is not None, "The adjacent native part needs an editable feature tree")
    sketch, pad = (feature for feature in native["features"] if feature.get("kind") != "plane")
    circle, = sketch["sketch"]["segments"]
    drive, = sketch["dimensions"]
    radius, length = circle["radius"], pad["depth"]
    sheets._require(sketch["name"] == "Sketch1" and pad["name"] == "Boss-Extrude1" and
                    circle.get("full_circle") and not circle.get("construction") and
                    circle["center"] == [0., 0., 0.] and drive.get("driving") and
                    _near(drive["system_value"] * 1000, radius) and pad.get("kind") == "extrude" and
                    pad.get("end") == "blind" and not pad.get("reverse") and not pad.get("both_directions") and
                    pad.get("parents") == ["Sketch1"] and not pad.get("draft"),
                    "Expected the original centered driving sketch and blind Pad")
    return radius, length


def _linked_parts(doc, source, layout, dimensions, same_solid):
    require = sheets._require
    models = sheets.model_roster(layout)
    bodies = {obj.Name: obj for obj in doc.Objects if obj.TypeId == "PartDesign::Body"}
    stored = doc.Meta.get(sheets.MODELS)
    if stored:
        bindings = json.loads(stored)
    else:
        key, = models
        body_name, = bodies
        bindings = {key: [body_name, doc.Meta.get(sheets.MODEL_SHA), doc.Meta.get(sheets.MODEL_TREE_SHA)]}
    require(set(bindings) == set(models) and
            set(bodies) == {entry[0] for entry in bindings.values()} and len(bodies) == len(models),
            "Expected the original editable parts for all sheets")
    parts = {}
    for key, name in models.items():
        body_name, data_sha, tree_sha = bindings[key]
        body = bodies[body_name]
        path = native_drawing._model_path(source, name)
        data = path.read_bytes()
        require(sha256(data).hexdigest() == data_sha, f"{path.name} changed on disk after Open")
        require(sheets.model_tree_sha(body) == tree_sha, f"Expected the original feature tree of {path.name}")
        linked = LinkedPart(body, path, data, _source_dimensions(path), dimensions(body))
        if not linked.changed:
            require(same_solid(body, path), f"Expected unchanged linked geometry for {path.name}")
        parts[key] = linked
    return parts


def write(doc, source, target, dimensions, same_solid, author_model):
    import FreeCAD as App

    payload = source.read_bytes()
    require = sheets._require
    require(sha256(payload).hexdigest() == doc.Meta.get(sheets.SOURCE_SHA),
            "The native drawing changed on disk after Open")
    _, streams = read_streams(payload)
    layout = sheets.read_sheets(streams)
    pages = tuple(obj for obj in doc.Objects if obj.TypeId == "TechDraw::DrawPage")
    require(tuple(page.Label for page in pages) == tuple(sheet.name for sheet in layout.sheets),
            "Native view placement Save As needs the original physical sheets in order")

    parts = _linked_parts(doc, source, layout, dimensions, same_solid)
    require(set(doc.RootObjects) <= {*pages, *(linked.body for linked in parts.values())},
            "The drawing has additional document objects")

    stock_template = Path(App.getResourceDir()) / "Mod" / "TechDraw" / "Templates" / "ISO" / "A4_Landscape_blank.svg"
    template_data = stock_template.read_bytes()
    positions = {}
    note_edits = {}
    for page, sheet in zip(pages, layout.sheets, strict=True):
        template = Path(page.Template.Template)
        require(template.is_file() and template.read_bytes() == template_data and
                _near(page.Scale, sheet.scale), "Expected the original A4 sheet and scale")
        views = [obj for obj in page.Views if obj.TypeId == "TechDraw::DrawViewPart"]
        notes = [obj for obj in page.Views if obj.TypeId == "TechDraw::DrawViewAnnotation"]
        require(len(views) == len(sheet.views) and len(notes) == len(sheet.notes) and
                len(page.Views) == len(views) + len(notes), "Sheet views or annotations changed")
        for note, old in zip(notes, sheet.notes, strict=True):
            require(len(note.Text) == 1 and not note.ExpressionEngine,
                    "Keep each sheet note as one line of plain text")
            if note.Text != [old.text] or not _same_position(note, old.center):
                require(len(notes) == 1, "Expected one editable note per sheet")
                note_edits[sheet.name] = (note.Text[0], _position(note))
        for view, old in zip(views, sheet.views, strict=True):
            body = parts[old.model.casefold()].body
            require(view.Label == old.name and view.Source == [body] and not view.ExpressionEngine and
                    view.Direction == App.Vector(0, 0, 1) and view.XDirection == App.Vector(1, 0, 0) and
                    _near(view.Rotation, 0) and _near(view.Scale, old.scale),
                    "Expected the original native Front view, reference and scale")
            if not _same_position(view, old.center):
                positions[sheet.name] = _position(view)

    if len(parts) == 1:
        part, = parts.values()
        if positions:
            from .native_drawing_sheet_positions import rewrite

            payload = rewrite(payload, positions, radius_mm=part.original[0])
        if part.changed:
            from .native_drawing_sheet_model_edit import rewrite

            payload = rewrite(payload, part.original, part.updated)
    elif positions or any(part.changed for part in parts.values()):
        from .native_drawing_sheet_distinct import rewrite

        payload = rewrite(payload, layout, positions, parts)

    if note_edits:
        from .native_drawing_sheet_notes import rewrite

        payload = rewrite(payload, note_edits)

    for part in parts.values():
        companion = target.with_name(part.path.name)
        if part.changed:
            author_model(part.body, companion)
            require(all(_near(a, b) for a, b in zip(_source_dimensions(companion), part.updated, strict=True)),
                    f"The saved part {part.path.name} lost its original driving dimensions")
        else:
            companion.write_bytes(part.data)
    require(all(part.path.read_bytes() == part.data for part in parts.values()) and
            sha256(source.read_bytes()).hexdigest() == doc.Meta.get(sheets.SOURCE_SHA),
            "The original drawing or linked part changed during Save As")
    target.write_bytes(payload)
