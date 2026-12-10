# SPDX-License-Identifier: LGPL-2.1-or-later
"""Validate document edits before passing loose profiles to the native writers."""
from math import isclose
from hashlib import sha256
from pathlib import Path
import json

import FreeCAD as App
import Part

from .native_body_position import require
from .rebuild_api import sketch_placement
from .sldtree.normalize import _plane


_STOCK_SIGNATURE = "FreeWorksSpareSketchStock"


def _features(body, doc, count):
    require(body.Placement.isIdentity() and not body.ExpressionEngine, "Retain the original body placement")
    require(set(obj.Name for obj in doc.RootObjects) == {body.Name},
            "Save As requires the single original body")
    require(len(body.Group) == 3+count, "Save As requires the original sketches and features")
    front, top, right, *features = body.Group
    for number, plane, name in zip((2, 3, 4), (front, top, right),
                                   ("Front Plane", "Top Plane", "Right Plane"), strict=True):
        frame = _plane({"source_id": number, "name": name, "suppressed": False})
        placement = sketch_placement(frame)
        require(plane.TypeId == "PartDesign::Plane" and plane.Label == name
                and plane.MapMode == "Deactivated" and not plane.ExpressionEngine
                and (plane.Placement.Base-placement.Base).Length < 1e-8
                and all((plane.Placement.Rotation.multVec(axis)-placement.Rotation.multVec(axis)).Length < 1e-8
                        for axis in (App.Vector(1, 0, 0), App.Vector(0, 1, 0), App.Vector(0, 0, 1))),
                "The original sketch datum planes must retain their placement")
    return features


def _independent_sketch(sketch, original=None):
    from .native_body_position import HISTORY
    from .native_loose_principal_planes import require_source_placement, source_plane
    from .sldtree.container import read_streams
    require(sketch.TypeId == "Sketcher::SketchObject", "Expected the original editable sketch")
    require(sketch.MapMode == "Deactivated" and not sketch.ExpressionEngine
            and not sketch.ExternalGeometry and not sketch.AttachmentSupport and not sketch.Exports
            and sketch.AttachmentOffset.isIdentity() and not sketch.MapReversed,
            "The sketch placement and geometry must remain independent")
    role = "XY_Plane" if original is None else source_plane(read_streams(original)[1][HISTORY])
    require_source_placement(sketch,role)
    return role


def _stock_signature(body, base, pad):
    require(base.TypeId == "Sketcher::SketchObject" and base.Label == "Sketch1"
            and pad.TypeId == "PartDesign::Pad" and pad.Label == "Boss-Extrude1"
            and body.Tip == pad and pad.Profile[0] == base and not pad.Profile[1]
            and base.MapMode == "Deactivated" and not base.ExternalGeometry and not base.AttachmentSupport
            and not base.ExpressionEngine and not pad.ExpressionEngine and not pad.BaseFeature
            and not pad.Suppressed and pad.Type == "Length" and pad.SideType == "One side" and not pad.Reversed
            and pad.AlongSketchNormal and not pad.UseCustomVector and pad.Refine
            and pad.Offset.Value == pad.TaperAngle.Value == 0.0,
            "Save As requires the original rectangular sketch and blind Pad")
    require(base.GeometryCount == 4 and all(isinstance(g, Part.LineSegment) and not base.getConstruction(i)
                                            for i, g in enumerate(base.Geometry)),
            "Retain the four original stock sketch edges")
    parts = [
        [tuple(base.Placement.toMatrix().A), tuple(pad.Placement.toMatrix().A), pad.Length.Value],
        [(tuple(g.StartPoint), tuple(g.EndPoint)) for g in base.Geometry],
        [(c.Type, c.First, c.FirstPos, c.Second, c.SecondPos, c.Value, c.Name) for c in base.Constraints],
    ]
    return sha256(json.dumps(parts).encode("ascii")).hexdigest()


def remember_spare(doc, body, path):
    from .part import SPARE_SKETCH_SOURCE

    try:
        base, pad, _ = _features(body, doc, 3)
        signature = _stock_signature(body, base, pad)
    except (AttributeError, KeyError, ValueError):
        return
    doc.Meta = {**doc.Meta, SPARE_SKETCH_SOURCE: sha256(Path(path).read_bytes()).hexdigest(),
                _STOCK_SIGNATURE: signature}


def write_document(doc, body, original, *, spare=False):
    """The saved bytes, read back through the open path before they are published (save safety S1)."""
    if not spare:
        from .native_loose_dim_kinds import PlainRefusal
        sketch, = _features(body, doc, 1)
        lost = _not_restored_refusal(sketch)
        if lost:
            raise PlainRefusal(lost)
    payload = _write_document(doc, body, original, spare=spare)
    if not spare:
        readback(sketch, payload)
    return payload


_DIMENSIONS = ("Distance", "DistanceX", "DistanceY", "Angle", "Radius", "Diameter")


def _sketch_summary(sketch):
    """Geometry points (mm) and driving dimensions [(name, type, value)] as reopening would show them."""
    shapes = []
    for i, g in enumerate(sketch.Geometry):
        points = [getattr(g, a) for a in ("StartPoint", "EndPoint", "Center") if hasattr(g, a)]
        sizes = [getattr(g, a) for a in ("Radius", "MajorRadius", "MinorRadius") if hasattr(g, a)]
        shapes.append((type(g).__name__, bool(sketch.getConstruction(i)),
                       [(p.x, p.y) for p in points], sizes))
    dims = sorted((c.Name, c.Type, round(c.Value, 6)) for i, c in enumerate(sketch.Constraints)
                  if c.Type in _DIMENSIONS and sketch.getDriving(i) and sketch.getActive(i))
    return shapes, dims


def _same_shapes(a, b, tol=1e-6):
    if len(a) != len(b):
        return False
    for (ta, ca, pa, sa), (tb, cb, pb, sb) in zip(a, b):
        if ta != tb or ca != cb or len(pa) != len(pb) or len(sa) != len(sb):
            return False
        if any(abs(x - y) > tol for p, q in zip(pa, pb) for x, y in zip(p, q)):
            return False
        if any(abs(x - y) > tol for x, y in zip(sa, sb)):
            return False
    return True


def readback(sketch, payload):
    """Refuse unless the written part opens again with the same sketch and dimensions."""
    import os
    import tempfile
    from . import part

    handle, temporary = tempfile.mkstemp(prefix="fw-readback-", suffix=".SLDPRT")
    check = None
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(payload)
        check = App.newDocument("FwReadback", hidden=True)
        opened = part._open_sketch_only_part(temporary, check)
        sketches = [o for o in check.Objects if o.TypeId == "Sketcher::SketchObject"]
        require(opened is not None and len(sketches) == 1,
                "The saved file did not open again as one sketch. Nothing was written")
        want_shapes, want_dims = _sketch_summary(sketch)
        got_shapes, got_dims = _sketch_summary(sketches[0])
        require(_same_shapes(want_shapes, got_shapes),
                "The saved sketch geometry did not read back as drawn. Nothing was written")
        # the writer names a dimension the sketch left unnamed (D1, D2, ...): only given names must match
        require(sorted(d[1:] for d in want_dims) == sorted(d[1:] for d in got_dims)
                and all(d in got_dims for d in want_dims if d[0]),
                "The saved dimensions did not read back (saved %s, read %s). Nothing was written"
                % (want_dims, got_dims))
    finally:
        if check is not None:
            App.closeDocument(check.Name)
        if os.path.exists(temporary):
            os.remove(temporary)


def _write_document(doc, body, original, *, spare=False):
    if spare:
        base, pad, sketch = _features(body, doc, 3)
        require(doc.Meta.get(_STOCK_SIGNATURE) == _stock_signature(body, base, pad),
                "The Pad and its stock sketch must stay as they were when opened. Save those edits as FCStd")
    else:
        require(body.Shape.isNull() and body.Tip is None,
                "Save As supports the original sketch-only part with no solid features")
        sketch, = _features(body, doc, 1)
    role = _independent_sketch(sketch, None if spare else original)
    _refuse_reference_dimensions(sketch)
    code = sketch.solve()
    if code != 0:
        from .native_loose_dim_kinds import PlainRefusal
        raise PlainRefusal(_solve_reason(sketch, code))
    if spare:
        require(sketch.Label == "Spare guide" and sketch.GeometryCount == 3,
                "Retain the original unused open sketch")
        return _write_polyline(sketch, original, spare=True)
    if sketch.GeometryCount == 3:
        return _write_polyline(sketch, original, role=role)
    if sketch.GeometryCount == 1:
        import Part
        from .native_undimensioned_ellipse import rewrite_archive

        ellipse = sketch.Geometry[0]
        require(isinstance(ellipse, Part.Ellipse) and not sketch.getConstruction(0)
                and sketch.ConstraintCount == 0 and role == "XY_Plane"
                and abs(ellipse.Center.z) < 1e-8 and abs(ellipse.XAxis.z) < 1e-8
                and abs(ellipse.XAxis.cross(ellipse.YAxis).z - 1.0) < 1e-8,
                "Retain the single original undimensioned ellipse on its Front Plane")
        return rewrite_archive(
            original, center_mm=(ellipse.Center.x, ellipse.Center.y),
            major_mm=ellipse.MajorRadius, minor_mm=ellipse.MinorRadius,
            axis=(ellipse.XAxis.x, ellipse.XAxis.y), label=sketch.Label,
        )
    if sketch.GeometryCount == 2:
        return _write_ellipse(sketch, original, role=role)
    if len(sketch.Geometry) == 5 or _is_circle_only(sketch):
        return _write_circle_arc(sketch, original, role=role)
    raise ValueError("Native writeback supports the measured three-line open sketch and full ellipse")


_CONSTRAINT_WORDS = {"Coincident": "coincident relation", "Horizontal": "horizontal relation",
                     "Vertical": "vertical relation", "DistanceX": "horizontal dimension",
                     "DistanceY": "vertical dimension", "Distance": "dimension", "Angle": "angle dimension",
                     "Radius": "radius dimension", "Diameter": "diameter dimension"}


def _constraint_words(sketch, numbers):
    """'the horizontal relation (constraint 3) and the vertical dimension D2 (constraint 4)' for FreeCAD's 1-based
    constraint numbers, as the Constraints list shows them."""
    parts = []
    for n in numbers:
        if 1 <= n <= len(sketch.Constraints):
            c = sketch.Constraints[n - 1]
            what = _CONSTRAINT_WORDS.get(c.Type, c.Type[:1].lower() + c.Type[1:] + " relation")
            parts.append("the %s%s (constraint %d)" % (what, " " + c.Name if c.Name else "", n))
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1] if parts else ""


def _solve_reason(sketch, code):
    """Plain words for a sketch that does not solve at Save As (FreeCAD's solve(): -2 redundant, -3 conflicting,
    -4 malformed constraints, else the solver failed)."""
    label = sketch.Label
    for attr, how, one, many in (
            ("ConflictingConstraints", "over defined", "%s conflicts with the rest of the sketch", "%s conflict"),
            ("RedundantConstraints", "over defined", "%s is not needed: the sketch already fixes what it sets",
             "%s are not needed: the sketch already fixes what they set"),
            ("MalformedConstraints", "broken", "%s no longer fits its geometry", "%s no longer fit their geometry")):
        numbers = list(getattr(sketch, attr, []) or [])
        words = _constraint_words(sketch, numbers)
        if words:
            state = (one if len(numbers) == 1 else many) % words
            return ("%s is %s: %s. Only a sketch that solves can be saved back to SOLIDWORKS. Delete %s "
                    "(usually the last one you added), or save as a FreeCAD file."
                    % (label, how, state, "it" if len(numbers) == 1 else "one of them"))
    return ("%s does not solve, so it can't be saved back to SOLIDWORKS. Undo the last change to the sketch, or save as "
            "a FreeCAD file." % label)


def _refuse_reference_dimensions(sketch):
    """A reference (driven) dimension added in FreeCAD has no SOLIDWORKS writer yet; without this it would be left
    out of the saved file without a word.  Driven dimensions that came from the SOLIDWORKS file keep their names."""
    from .native_loose_dim_kinds import PlainRefusal
    added = [i + 1 for i, c in enumerate(sketch.Constraints)
             if c.Type in _DIMENSIONS and not c.Name and not sketch.getDriving(i)]
    if added:
        raise PlainRefusal("FreeCAD can't write a reference (driven) dimension into this SOLIDWORKS sketch yet: %s. "
                           "Make it a driving dimension, delete it, or save as a FreeCAD file."
                           % _constraint_words(sketch, added))


def _driver(sketch, expected):
    constraints = sketch.Constraints
    require(len(constraints) == len(expected)
            and {(item.Type, item.First, item.FirstPos, item.Second, item.SecondPos, item.Name)
                 for item in constraints} == expected,
            "The original sketch relations and driving D1 must remain in place")
    driver = next(i for i, constraint in enumerate(constraints) if constraint.Name == "D1")
    require(sketch.getDriving(driver), "D1 must still drive the original sketch")
    return sketch.getDatum(driver).Value


def _refuse_line_sketch_changes(sketch, original, *, spare=False):
    """Plain words for changes the three-line SOLIDWORKS sketch writers cannot carry yet (the audit of 12-04): new,
    deleted or construction geometry, a renamed sketch (the edit writer left the new name out without a word) and a
    renamed dimension (it got the "can add a vertical or aligned dimension" text)."""
    from .native_body_position import HISTORY
    from .native_loose_d1_create import _label
    from .native_loose_dim_kinds import PlainRefusal
    from .sldtree.archive import read_names
    from .sldtree.container import read_streams
    lines = sketch.Geometry
    if (len(lines) != 3 or not all(isinstance(g, Part.LineSegment) for g in lines)
            or any(sketch.getConstruction(i) for i in range(len(lines)))):
        raise PlainRefusal("FreeCAD can't write new, deleted or construction sketch geometry into this SOLIDWORKS "
                           "sketch yet: %s keeps the three lines it was opened with (it now has %d curves%s). Undo "
                           "that change, or save as a FreeCAD file."
                           % (sketch.Label, len(lines), ", some for construction" if any(
                               sketch.getConstruction(i) for i in range(len(lines))) else ""))
    if original is None:
        return
    try:
        history = read_streams(original)[1][HISTORY]
        name = _spare_label(original) if spare else _label(history)
        known = {n.value for n in read_names(history)}
    except Exception:
        return
    if sketch.Label != name:
        raise PlainRefusal('FreeCAD can\'t rename a SOLIDWORKS sketch yet: this sketch is "%s" in the file and "%s" now. '
                           "Rename it back, or save as a FreeCAD file." % (name, sketch.Label))
    renamed = sorted({c.Name for c in sketch.Constraints if c.Type in _DIMENSION_TYPES and c.Name and c.Name not in known})
    if renamed:
        raise PlainRefusal("FreeCAD can't write a renamed dimension into this SOLIDWORKS sketch yet (%s: the file has "
                           "no dimension of that name). Rename it back, or save as a FreeCAD file." % ", ".join(renamed))


def _spare_label(original):
    """The file name of the unused sketch after the Pad (SpareAfterPad): the last sketch in the feature tree. _label
    reads the first sketch record, which there is the Pad's own sketch."""
    from .native_history_levels import _tree
    names = [f.get("name") for f in (_tree(original) or {}).get("features", []) if f.get("type") == "ProfileFeature"]
    return names[-1]


def _write_polyline(sketch, original, *, spare=False, role="XY_Plane"):
    vertical = role=="YZ_Plane" and any(c.Type=="DistanceY" and c.Name=="D1" for c in sketch.Constraints)
    expected = {
        ("Coincident", 0, 2, 1, 1, ""),
        ("Coincident", 1, 2, 2, 1, ""),
        ("Vertical" if vertical else "Horizontal", 0, 0, -2000, 0, ""),
    }
    _refuse_line_sketch_changes(sketch, original, spare=spare)
    lines = sketch.Geometry
    require(all(isinstance(curve, Part.LineSegment) and not sketch.getConstruction(i)
                for i, curve in enumerate(lines)), "Retain the same three native sketch lines")
    require(all((a.EndPoint-b.StartPoint).Length < 1e-7
                for a, b in zip(lines, lines[1:])), "Retain the original open polyline joints")
    vertices = (lines[0].StartPoint, *(line.EndPoint for line in lines))
    require(all(isclose(point.z, 0, abs_tol=1e-8) for point in vertices), "The open sketch must stay planar")
    coordinates = [(point.x, point.y) for point in vertices]
    if not spare and role == "XY_Plane":
        edited = _edited_kinds(sketch, expected, original, coordinates)
        if edited is not None:
            return edited
    if not spare and role == "XY_Plane" and sketch.ConstraintCount == 2:
        from .native_free_orientation_polyline import join_constraints, rewrite_archive

        try:
            join_constraints(sketch)
            return rewrite_archive(original, points_mm=coordinates, sketch_name=sketch.Label)
        except ValueError as refusal:      # a relation of a sketch that had one deleted, or a join deleted
            if "without a native line relation" in str(refusal) or "coincident joins" in str(refusal):
                _refuse_relation_change(sketch, expected, refusal)
            raise
    if (not spare and role == "XY_Plane" and len(sketch.Constraints) == len(expected)
            and {(c.Type, c.First, c.FirstPos, c.Second, c.SecondPos, c.Name) for c in sketch.Constraints} == expected
            and _same_file_points(original, coordinates) and sketch.Label == _label_of(original)):
        from .native_loose_dim_add import deleted_first_kind
        if deleted_first_kind(original):    # its one dimension deleted in SOLIDWORKS (V/A/G 03), saved unchanged
            return original
    if not spare and role == "XY_Plane" and len(sketch.Constraints) == len(expected):
        from .native_undimensioned_polyline import rewrite_archive
        from .part import SKETCH_ONLY_HORIZONTAL_DRIVER

        if {(c.Type, c.First, c.FirstPos, c.Second, c.SecondPos, c.Name) for c in sketch.Constraints} != expected:
            _refuse_relation_change(sketch, expected)
        require({(c.Type, c.First, c.FirstPos, c.Second, c.SecondPos, c.Name) for c in sketch.Constraints} == expected
                and all(sketch.getActive(i) and not sketch.getVirtualSpace(i) for i in range(len(expected))),
                "Retain the original horizontal relation and the two coincident joints")
        removed_driver = sketch.Document.Meta.get(SKETCH_ONLY_HORIZONTAL_DRIVER) == sketch.Name
        return rewrite_archive(original, points_mm=coordinates, sketch_name=sketch.Label,
                               permit_driver_removal=removed_driver)

    expected.add(("DistanceY" if vertical else "DistanceX", 0, 1, 0, 2, "D1"))
    if spare:
        from .native_spare_polyline import rewrite_archive

        expected.add(("Horizontal", 2, 0, -2000, 0, ""))
        value = _driver(sketch, expected)
        return rewrite_archive(original, points_mm=coordinates, dimension_mm=value)
    from .native_loose_polyline import rewrite_archive

    if (not vertical and role == "XY_Plane"
            and {(c.Type, c.First, c.FirstPos, c.Second, c.SecondPos, c.Name) for c in sketch.Constraints} == expected
            and len(sketch.Constraints) == len(expected) and _same_file_points(original, coordinates)
            and sketch.Label == _label_of(original)):
        from .native_loose_dim_add import deleted_second_kind
        if deleted_second_kind(original):   # D1 kept, its D2 deleted in SOLIDWORKS (H2 04), saved unchanged
            return original
    added = None if vertical or role != "XY_Plane" else _added_driver(sketch, expected, original, coordinates)
    if added is None and not vertical and role == "XY_Plane":
        added = _added_kind(sketch, expected, original, coordinates)
    if added is not None:
        return added
    try:
        value = _driver(sketch, expected)
    except ValueError as refusal:
        _explain_dimensions(sketch, expected, original, refusal)
        raise
    return rewrite_archive(original, points_mm=coordinates, dimension_mm=value, sketch_name=sketch.Label,
                           role=role,axis="y" if vertical else "x")


def _added_driver(sketch, expected, original, coordinates):
    """A horizontal D1 the user added in FreeCAD to a native sketch whose original has no live D1 (never
    dimensioned, or D1 deleted).  Guarded by the NativeD1Create option; returns None to keep the existing path.
    The solved endpoints are written first by the existing undimensioned writer, then D1 is added or re-added
    on that geometry (its value is the solved first-line length)."""
    from .native_loose_d1_create import needs_new_d1, source_for_new_d1
    from .native_undimensioned_polyline import rewrite_archive

    if not needs_new_d1(original):
        return None

    joins = {item for item in expected if item[5] == ""}
    constraints = sketch.Constraints
    fields = [(c.Type, c.First, c.FirstPos, c.Second, c.SecondPos) for c in constraints]
    extra = [i for i, f in enumerate(fields) if f + ("",) not in joins]
    if len(constraints) != len(joins) + 1 or len(extra) != 1 or {f + ("",) for i, f in enumerate(fields) if i != extra[0]} != joins:
        return None
    i = extra[0]
    if (fields[i] not in (("DistanceX", 0, 1, 0, 2), ("Distance", 0, 1, 0, 2), ("Distance", 0, 0, -2000, 0))
            or constraints[i].Name not in ("", "D1") or not sketch.getDriving(i) or not sketch.getActive(i)
            or sketch.getVirtualSpace(i) or any(c.Name for j, c in enumerate(constraints) if j != i)):
        return None
    from .native_loose_dim_add import deleted_first_kind
    gone = deleted_first_kind(original)
    if gone is not None:        # another kind than the one deleted in SOLIDWORKS (sw-dims-06 H/V/A/G ladders)
        from .native_loose_dim_kinds import PlainRefusal
        raise PlainRefusal(_readd_other_kind(gone))
    value = sketch.getDatum(i).Value
    require(isclose(coordinates[1][0] - coordinates[0][0], value, abs_tol=1e-9)
            and isclose(coordinates[1][1], coordinates[0][1], abs_tol=1e-9),
            "The added D1 must measure the solved horizontal first line")
    moved = rewrite_archive(original, points_mm=coordinates, sketch_name=sketch.Label)
    added = source_for_new_d1(moved)
    require(added is not None, "The native sketch could not take a new D1")
    return added


# FreeCAD constraint (type, first, first pos, second, second pos) -> measured native kind (native_loose_dim_add)
_FIRST_KINDS = {("DistanceY", 1, 1, 1, 2): "vertical", ("DistanceY", 1, 0, -2000, 0): "vertical",
                ("Distance", 1, 1, 1, 2): "aligned", ("Distance", 1, 0, -2000, 0): "aligned",
                # point to point (runs\sw-dims-05): first point to the third (horizontal) or the fourth (vertical)
                ("DistanceX", 0, 1, 1, 2): "hor-points", ("DistanceX", 0, 1, 2, 1): "hor-points",
                ("DistanceY", 0, 1, 2, 2): "vert-points"}
_SECOND_KINDS = {("DistanceX", 2, 1, 2, 2): "second-horizontal", ("DistanceX", 2, 0, -2000, 0): "second-horizontal",
                 ("DistanceY", 1, 1, 1, 2): "second-vertical", ("DistanceY", 1, 0, -2000, 0): "second-vertical"}
_D1 = ("DistanceX", 0, 1, 0, 2)
_THIRD_FORMS = {("Distance", 2, 1, 2, 2), ("Distance", 2, 0, -2000, 0)}     # aligned D3 on the third line


def _measured_mm(kind, coordinates):
    if kind == "hor-points":
        return coordinates[2][0] - coordinates[0][0]
    if kind == "vert-points":
        return coordinates[3][1] - coordinates[0][1]
    (x1, y1), (x2, y2) = coordinates[1:3] if kind in ("vertical", "aligned", "second-vertical") else coordinates[2:4]
    if kind in ("aligned", "third-aligned"):
        return ((x2 - x1) ** 2 + (y2 - y1) ** 2) ** .5
    return y2 - y1 if kind.endswith("vertical") else x2 - x1


def _same_file_points(original, coordinates):
    """True when the solved sketch points (mm) are the file's own (within 1e-9 mm)."""
    from .native_body_position import HISTORY, codecs
    from .native_loose_d1_create import _points
    try:
        pts = _points(codecs()[0]["parse_archive"](original).streams[HISTORY].expanded)
    except (ValueError, KeyError):
        return False
    return len(pts) == len(coordinates) and all(isclose(a[0] * 1000, b[0], abs_tol=1e-9)
                                                and isclose(a[1] * 1000, b[1], abs_tol=1e-9)
                                                for a, b in zip(pts, coordinates))


def _label_of(original):
    from .native_body_position import HISTORY, codecs
    from .native_loose_d1_create import _label
    return _label(codecs()[0]["parse_archive"](original).streams[HISTORY].expanded)


_READD_WORDS = {"vertical": "a vertical dimension on the second line", "aligned": "an aligned dimension on the second line",
                "angle": "the angle between the first two lines",
                "second-horizontal": "the horizontal dimension on the third line"}


def _readd_other_kind(gone):
    """The refusal for a dimension added in FreeCAD after another kind was deleted in the SOLIDWORKS file (sw-dims-06
    V-then-A, A-then-V, V-then-G, H-then-V measure what SOLIDWORKS writes; until then only the same kind)."""
    return ("A dimension was deleted from this sketch in the SOLIDWORKS file. FreeCAD can add back only the same one "
            "(%s) for now. Delete the new dimension and add that one, or save as a FreeCAD file."
            % _READD_WORDS.get(gone, "the deleted one"))


def _added_kind(sketch, expected, original, coordinates):
    """A vertical or aligned dimension the user added to the second line of a never-dimensioned native sketch, or a
    second horizontal (third line) or vertical (second line) dimension next to its live D1.  Guarded by the
    NativeD1Create option; returns None to keep the existing path (which then explains the refusal).  The solved
    geometry (and D1) is written first by the existing writers, then the new dimension is added on it."""
    from .native_counterbore_pmi import PMI
    from .native_loose_d1_create import Refused, enabled
    from .native_loose_dim_add import POINTS, add_first_dim, add_point_dim, add_second_dim
    from .native_loose_dim_kinds import PlainRefusal
    from .sldtree.container import read_streams

    if not enabled():
        return None
    joins = {item for item in expected if item[5] == ""}
    constraints = sketch.Constraints
    fields = [(c.Type, c.First, c.FirstPos, c.Second, c.SecondPos) for c in constraints]
    extra = [i for i, f in enumerate(fields) if f + ("",) not in joins]
    if ({f + ("",) for i, f in enumerate(fields) if i not in extra} != joins or len(constraints) != len(joins) + len(extra)
            or any(constraints[i].Type not in _DIMENSION_TYPES or not sketch.getDriving(i) or not sketch.getActive(i)
                   or sketch.getVirtualSpace(i) for i in extra)):   # a relation: the existing path explains it
        return None
    never = PMI not in read_streams(original)[1]
    try:
        if len(extra) == 1 and never and _is_angle2(constraints[extra[0]]):
            i, = extra
            if constraints[i].Name not in ("", "D1"):
                return None
            from .native_loose_dim_add import add_corner2_angle
            value = _corner2_value(sketch.getDatum(i).Value, coordinates)
            from .native_undimensioned_polyline import rewrite_archive
            moved = rewrite_archive(original, points_mm=coordinates, sketch_name=sketch.Label)
            return add_corner2_angle(moved, value=value)
        if len(extra) == 1 and never and _is_angle(constraints[extra[0]]):
            i, = extra
            if constraints[i].Name not in ("", "D1"):
                return None
            from .native_loose_dim_add import add_first_angle
            value = _angle_value(sketch.getDatum(i).Value, coordinates)
            from .native_undimensioned_polyline import rewrite_archive
            moved = rewrite_archive(original, points_mm=coordinates, sketch_name=sketch.Label)
            return add_first_angle(moved, value=value)
        if len(extra) == 1 and never:
            i, = extra
            kind = _FIRST_KINDS.get(fields[i])
            if kind is None or constraints[i].Name not in ("", "D1"):
                return None
            require(isclose(sketch.getDatum(i).Value, _measured_mm(kind, coordinates), abs_tol=1e-9),
                    "The added dimension must measure the solved sketch line")
            from .native_undimensioned_polyline import rewrite_archive
            moved = rewrite_archive(original, points_mm=coordinates, sketch_name=sketch.Label)
            return add_point_dim(moved, kind) if kind in POINTS else add_first_dim(moved, kind)
        if len(extra) == 1 and not never and not _has_live_driver(original):
            # the first dimension deleted in SOLIDWORKS and added again here (runs\sw-dims-01 V-vertical, A-aligned,
            # G-angular 03 -> 04): written as SOLIDWORKS re-adds it, the same kind only
            from .native_loose_dim_add import deleted_first_kind, readd_first_dim
            i, = extra
            if constraints[i].Name not in ("", "D1"):
                return None
            kind = "angle" if _is_angle(constraints[i]) else _FIRST_KINDS.get(fields[i])
            gone = deleted_first_kind(original)
            if gone is not None and kind != gone:
                raise PlainRefusal(_readd_other_kind(gone))
            if kind is None or kind != gone:
                return None
            if kind == "angle":
                value = _angle_value(sketch.getDatum(i).Value, coordinates)
            else:
                require(isclose(sketch.getDatum(i).Value, _measured_mm(kind, coordinates), abs_tol=1e-9),
                        "The added dimension must measure the solved sketch line")
                value = None
            if not _same_file_points(original, coordinates):
                raise PlainRefusal("The dimension can be added back to this SOLIDWORKS sketch only with its lines where "
                                   "they are in the file. Undo the move, or save as a FreeCAD file.")
            require(sketch.Label == _label_of(original), "Keep the SOLIDWORKS sketch name to save this sketch back "
                    "(or save as a FreeCAD file)")
            return readd_first_dim(original, kind, value=value)
        if len(extra) == 2 and not never and _has_live_driver(original):
            d1 = [i for i in extra if fields[i] == _D1 and constraints[i].Name == "D1"]
            if len(d1) != 1:
                return None
            i, = [j for j in extra if j != d1[0]]
            if _is_angle(constraints[i]):      # the angle between the first two lines as D2 (sw-dims-05 G-as-D2)
                if constraints[i].Name not in ("", "D2"):
                    return None
                from .native_loose_dim_add import add_second_angle
                value = sketch.getDatum(d1[0]).Value
                require(isclose(coordinates[1][0] - coordinates[0][0], value, abs_tol=1e-9),
                        "The dimensions must measure the solved sketch lines")
                angle = _angle_value(sketch.getDatum(i).Value, coordinates)
                from .native_loose_polyline import rewrite_archive
                moved = rewrite_archive(original, points_mm=coordinates, dimension_mm=value, sketch_name=sketch.Label)
                return add_second_angle(moved, value=angle)
            kind = _SECOND_KINDS.get(fields[i])
            if kind is None or constraints[i].Name not in ("", "D2"):
                return None
            from .native_loose_dim_add import deleted_second_kind, readd_second_dim
            if deleted_second_kind(original) is not None:
                # the second horizontal D2 deleted in SOLIDWORKS and added again here (runs\sw-dims-01
                # H2-second-horizontal 04 -> 05): only with D1 and the lines as they are in the file
                if kind != deleted_second_kind(original):
                    raise PlainRefusal(_readd_other_kind(deleted_second_kind(original)))
                if not _same_file_points(original, coordinates):
                    raise PlainRefusal("The dimension can be added back to this SOLIDWORKS sketch only with its lines "
                                       "where they are in the file. Undo the move, or save as a FreeCAD file.")
                require(sketch.Label == _label_of(original), "Keep the SOLIDWORKS sketch name to save this sketch back "
                        "(or save as a FreeCAD file)")
                require(isclose(sketch.getDatum(i).Value, _measured_mm(kind, coordinates), abs_tol=1e-9),
                        "The dimensions must measure the solved sketch lines")
                return readd_second_dim(original, kind)
            value = sketch.getDatum(d1[0]).Value
            require(isclose(coordinates[1][0] - coordinates[0][0], value, abs_tol=1e-9)
                    and isclose(sketch.getDatum(i).Value, _measured_mm(kind, coordinates), abs_tol=1e-9),
                    "The dimensions must measure the solved sketch lines")
            from .native_loose_polyline import rewrite_archive
            moved = rewrite_archive(original, points_mm=coordinates, dimension_mm=value, sketch_name=sketch.Label)
            return add_second_dim(moved, kind)
        if len(extra) == 3 and not never and _has_live_driver(original):
            # a vertical D2 (second line) and an aligned D3 (third line) next to D1 (runs\sw-dims-01 M-mixed-D2-D3)
            d1 = [i for i in extra if fields[i] == _D1 and constraints[i].Name == "D1"]
            d2 = [i for i in extra if _SECOND_KINDS.get(fields[i]) == "second-vertical" and constraints[i].Name in ("", "D2")]
            d3 = [i for i in extra if fields[i] in _THIRD_FORMS and constraints[i].Name in ("", "D3")]
            if len(d1) != 1 or len(d2) != 1 or len(d3) != 1:
                return None
            value = sketch.getDatum(d1[0]).Value
            require(isclose(coordinates[1][0] - coordinates[0][0], value, abs_tol=1e-9)
                    and isclose(sketch.getDatum(d2[0]).Value, _measured_mm("second-vertical", coordinates), abs_tol=1e-9)
                    and isclose(sketch.getDatum(d3[0]).Value, _measured_mm("third-aligned", coordinates), abs_tol=1e-9),
                    "The dimensions must measure the solved sketch lines")
            from .native_loose_dim_add import add_third_dim
            from .native_loose_polyline import rewrite_archive
            moved = rewrite_archive(original, points_mm=coordinates, dimension_mm=value, sketch_name=sketch.Label)
            return add_third_dim(add_second_dim(moved, "second-vertical"))
    except Refused:
        return None
    return None


def _is_angle(c):
    """An angle between the first two lines (any FreeCAD form: two lines, or two lines at chosen endpoints)."""
    return c.Type == "Angle" and {c.First, c.Second} == {0, 1}


def _is_angle2(c):
    """An angle between the second and third lines (their corner at the third sketch point)."""
    return c.Type == "Angle" and {c.First, c.Second} == {1, 2}


def _corner2_value(degrees, coordinates):
    """The measured second-corner angle (radians) that FreeCAD's datum names (its size: the GUI's two-line angle at
    the corner is ("Angle", 1, 2, 2, 1) = the sector SOLIDWORKS measured, sw-dims-05 G-corner2), or Refused."""
    from math import radians
    from .native_loose_d1_create import Refused
    from .native_loose_dim_add import corner2_sectors
    (_, b), _, _, _ = corner2_sectors([(x / 1000.0, y / 1000.0) for x, y in coordinates])
    if abs(radians(abs(degrees)) - b) >= 1e-8:
        raise Refused("the angle does not measure the solved corner between the second and third lines on the side "
                      "SOLIDWORKS measured")
    return b


def _angle_value(degrees, coordinates):
    """The measured sector angle (radians) that FreeCAD's angle datum (degrees) names, or Refused."""
    from math import radians
    from .native_loose_d1_create import Refused
    from .native_loose_dim_add import angle_sectors
    sectors, _, _, _ = angle_sectors([(x / 1000.0, y / 1000.0) for x, y in coordinates[:3]])
    value = radians(degrees)
    match = [v for v in sectors if abs(v - value) < 1e-8]
    if len(match) != 1:
        raise Refused("the angle does not measure the solved corner between the first two lines")
    return match[0]


# native_loose_dim_add.edit_kinds kind -> the FreeCAD constraints that stand for it (type, first, pos, second, pos)
_EDIT_FORMS = {"horizontal": {_D1},
               "second-horizontal": {("DistanceX", 2, 1, 2, 2), ("DistanceX", 2, 0, -2000, 0)},
               "second-vertical": {("DistanceY", 1, 1, 1, 2), ("DistanceY", 1, 0, -2000, 0)},
               "third-aligned": _THIRD_FORMS,
               "vertical": {("DistanceY", 1, 1, 1, 2), ("DistanceY", 1, 0, -2000, 0)},
               "aligned": {("Distance", 1, 1, 1, 2), ("Distance", 1, 0, -2000, 0)},
               "hor-points": {("DistanceX", 0, 1, 1, 2), ("DistanceX", 0, 1, 2, 1)},
               "vert-points": {("DistanceY", 0, 1, 2, 2)}}
_KIND_WORDS = {"hor-points": "horizontal distance between points", "vert-points": "vertical distance between points",
               "angle2": "angle at the second corner", "second-angle": "angle", "third-aligned": "aligned"}
_KEEP_ADDED = ("This SOLIDWORKS sketch has dimensions that FreeCAD added (%s). FreeCAD can save new values for them "
               "and a moved sketch, but not a deleted or another new dimension in this sketch yet. Undo that change to "
               "save this SOLIDWORKS file.")


def _edit_form(kind, c, field):
    """The FreeCAD constraint c (field = its type, first, pos, second, pos) stands for an added dimension of kind."""
    if kind in ("angle", "second-angle"):
        return _is_angle(c)
    if kind == "angle2":
        return _is_angle2(c)
    return field in _EDIT_FORMS[kind]


def _edited_kinds(sketch, expected, original, coordinates):
    """A re-save of a native sketch that carries dimensions FreeWorks added (vertical, aligned, a second dimension next
    to D1, or the angle; native_loose_dim_add.edit_kinds).  Their FreeCAD constraints keep their places; values and
    the solved points are written in place (edit_dims).  Returns None when the original has no such dimension."""
    from .native_loose_d1_create import Refused, enabled
    from .native_loose_dim_add import edit_dims, edit_kinds, edit_values
    from .native_loose_dim_kinds import PlainRefusal
    try:
        roster = edit_kinds(original)
    except Refused:
        return None
    names = ", ".join("%s %s" % (name, _KIND_WORDS.get(kind, kind.replace("second-", ""))) for name, kind in roster)
    if not enabled():
        raise PlainRefusal("Saving dimensions FreeCAD added to SOLIDWORKS sketches is switched off on this computer "
                           "(NativeD1Create under Tools > Edit parameters). Save this file as a FreeCAD file instead.")
    _refuse_relation_change(sketch, expected)
    joins = {item[:5] for item in expected if item[5] == ""}
    constraints = sketch.Constraints
    fields = [(c.Type, c.First, c.FirstPos, c.Second, c.SecondPos) for c in constraints]
    extra = [i for i, f in enumerate(fields) if f not in joins]
    third = None
    if [kind for _, kind in roster] == ["horizontal", "second-vertical"] and len(extra) == len(roster) + 1:
        # an aligned D3 on the third line next to the file's D1 and vertical D2 (runs\sw-dims-01 M-mixed-D2-D3):
        # the file is edited first, then D3 is added on it
        found = [i for i in extra if fields[i] in _THIRD_FORMS and constraints[i].Name in ("", "D3")]
        if len(found) == 1 and sketch.getDriving(found[0]) and sketch.getActive(found[0]) \
                and not sketch.getVirtualSpace(found[0]):
            third = found[0]
            extra = [i for i in extra if i != third]
    if ({f for i, f in enumerate(fields) if i not in extra and i != third} != joins
            or len(constraints) != len(joins) + len(extra) + (third is not None) or len(extra) != len(roster)):
        raise PlainRefusal(_KEEP_ADDED % names)
    chosen = {}
    for name, kind in roster:
        found = [i for i in extra if i not in chosen.values() and constraints[i].Name in ("", name)
                 and _edit_form(kind, constraints[i], fields[i])]
        if len(found) != 1:
            raise PlainRefusal(_KEEP_ADDED % names)
        chosen[name] = found[0]
    if any(not sketch.getDriving(i) or not sketch.getActive(i) or sketch.getVirtualSpace(i) for i in chosen.values()):
        raise PlainRefusal(_KEEP_ADDED % names)
    d1 = sketch.getDatum(chosen["D1"]).Value if dict(roster)["D1"] == "horizontal" else None
    try:
        expect = edit_values(original, coordinates, d1_mm=d1)
        for name, i in chosen.items():
            kind, value = expect[name]
            datum = sketch.getDatum(i).Value
            if kind in ("angle", "second-angle", "angle2"):
                measured = (_corner2_value if kind == "angle2" else _angle_value)(datum, coordinates)
                require(abs(measured - value) < 1e-12, "The angle must measure the solved corner on the side it was added")
            else:
                require(isclose(datum, value * 1000, abs_tol=1e-9), "%s must measure the solved sketch line" % name)
        if third is not None:
            require(isclose(sketch.getDatum(third).Value, _measured_mm("third-aligned", coordinates), abs_tol=1e-9),
                    "D3 must measure the solved sketch line")
            from .native_loose_dim_add import add_third_dim
            return add_third_dim(edit_dims(original, coordinates, d1_mm=d1))
        return edit_dims(original, coordinates, d1_mm=d1)
    except Refused as refusal:
        raise PlainRefusal("FreeCAD can't save this change to the dimensions it added to this SOLIDWORKS sketch (%s): %s. "
                           "Undo that change to save this SOLIDWORKS file." % (names, refusal)) from refusal


_NOT_RESTORED = "FwDimsNotRestored:"


def _mark_not_restored(sketch, names):
    """Record in doc.Meta the file dimensions this sketch opened without ('*' = the restore stopped), so Save As
    refuses instead of writing the sketch without them (open fidelity R6)."""
    meta = dict(sketch.Document.Meta)
    meta[_NOT_RESTORED + sketch.Name] = ",".join(names)
    sketch.Document.Meta = meta


def restore_added_dimensions(sketch, original):
    """_restore_added_dimensions with a visible notice (open fidelity R6): a dimension stored in the file that the
    sketch opens without, or a restore that stops, is a Report view warning naming it, and Save As refuses until it
    is back."""
    from . import warn
    missing = []
    try:
        restored = _restore_added_dimensions(sketch, original, missing)
    except Exception as exc:
        _mark_not_restored(sketch, ["*"])
        warn("%s: the dimensions stored in the SOLIDWORKS file could not all be read (%s). Save As to SOLIDWORKS is "
             "off for this sketch; reopen the file, or save as a FreeCAD file." % (sketch.Label, exc))
        raise
    if missing:
        _mark_not_restored(sketch, missing)
        warn("%s opened without dimension%s %s from the SOLIDWORKS file: FreeCAD could not add %s without moving the "
             "sketch. Save As to SOLIDWORKS is off for this sketch until %s back; reopen the file, or save as a "
             "FreeCAD file." % (sketch.Label, "s" if len(missing) > 1 else "", ", ".join(missing),
                                "them" if len(missing) > 1 else "it", "they are" if len(missing) > 1 else "it is"))
    return restored


def _not_restored_refusal(sketch):
    """The plain refusal when this sketch opened without a dimension its file holds and it is still missing."""
    names = dict(sketch.Document.Meta).get(_NOT_RESTORED + sketch.Name)
    if not names:
        return None
    have = {c.Name for c in sketch.Constraints}
    lost = [n for n in names.split(",") if n == "*" or n not in have]
    if not lost:
        return None
    what = ("its dimensions" if "*" in lost else
            "dimension%s %s" % ("s" if len(lost) > 1 else "", ", ".join(lost)))
    return ("%s opened without %s from the SOLIDWORKS file, so saving it back would drop %s. Reopen the file, or "
            "save as a FreeCAD file." % (sketch.Label, what, "them" if len(lost) > 1 or "*" in lost else "it"))


def _restore_added_dimensions(sketch, original, missing):
    """On open: give the dimensions FreeWorks added to a native sketch (edit_kinds) their FreeCAD constraints, named as
    in SOLIDWORKS, where the tree rebuild did not (it binds only a single linear dimension).  Each one must leave the
    solved sketch where it is; one that does not is taken out again (the sketch then opens without it, and Save As
    explains).  Returns the names restored."""
    import Sketcher
    from .native_loose_d1_create import Refused, _points
    from .native_loose_dim_add import angle_sectors, edit_values
    if len(sketch.Geometry) == 5 or _is_circle_only(sketch):
        return restore_circle_diameter(sketch, original, missing)
    from .native_body_position import HISTORY, codecs
    try:
        streams = {k: v.expanded for k, v in codecs()[0]["parse_archive"](original).streams.items()}
        pts = [(x * 1000, y * 1000) for x, y in _points(streams[HISTORY])]
        values = edit_values(original, pts)
    except (Refused, KeyError, ValueError):
        return []

    def points():
        return [(g.StartPoint.x, g.StartPoint.y, g.EndPoint.x, g.EndPoint.y) for g in sketch.Geometry]

    before = points()
    restored = []
    for name, (kind, value) in values.items():
        present = [i for i, c in enumerate(sketch.Constraints)
                   if _edit_form(kind, c, (c.Type, c.First, c.FirstPos, c.Second, c.SecondPos))]
        if present:
            if sketch.Constraints[present[0]].Name != name:
                sketch.renameConstraint(present[0], name)
            continue
        if kind == "angle2":
            forms = [("Angle", 1, 2, 2, 1, value)]          # FreeCAD's two-line angle at the corner (the GUI's)
        elif kind in ("angle", "second-angle"):
            (a, _), _, _, _ = angle_sectors([(x / 1000, y / 1000) for x, y in pts[:3]])
            # sector "a" runs from the first line to the second, sector "b" from the second line to the first reversed
            forms = ([("Angle", 0, 1, 1, 1, value), ("Angle", 0, 1, value)] if abs(value - a) < 1e-12
                     else [("Angle", 1, 1, 0, 2, value)])
        else:
            form = sorted(_EDIT_FORMS[kind])[-1] if kind != "horizontal" else _D1
            forms = [form + (value * 1000,)]
        for args in forms:
            index = sketch.addConstraint(Sketcher.Constraint(*args))
            if sketch.solve() == 0 and all(abs(a - b) < 1e-9 for p, q in zip(points(), before) for a, b in zip(p, q)):
                sketch.renameConstraint(index, name)
                restored.append(name)
                break
            sketch.delConstraint(index)
            sketch.solve()
        else:
            missing.append(name)
    return restored


_KIND_OF = {"DistanceY": "vertical", "Distance": "aligned", "Angle": "angle", "Radius": "radius", "Diameter": "diameter"}


_SWITCHED_OFF = ("Adding dimensions to SOLIDWORKS sketches is switched off on this computer (NativeD1Create under "
                 "Tools > Edit parameters). "
                 "Delete the new dimension to save this SOLIDWORKS file.")


def _refuse_relation_change(sketch, expected, refusal=None):
    """A relation (Parallel, Equal, Block, Coincident, ...) added in FreeCAD to a native line sketch, or one of its
    relations deleted, has no writer yet.  Before, an added relation failed with FreeCAD's "Invalid constraint id"
    or the generic "relations must remain in place" text."""
    from collections import Counter
    from .native_loose_dim_kinds import PlainRefusal
    have = Counter((c.Type, c.First, c.FirstPos, c.Second, c.SecondPos) for c in sketch.Constraints
                   if c.Type not in _DIMENSION_TYPES)
    want = Counter(item[:5] for item in expected if item[0] not in _DIMENSION_TYPES)
    added, gone = have - want, want - have
    if not added and not gone:
        return
    words = []
    if added:
        words.append("%s added" % ", ".join(sorted({f[0] for f in added})))
    if gone:
        words.append("%s deleted" % ", ".join(sorted({f[0] for f in gone})))
    raise PlainRefusal("FreeCAD can't write a changed sketch relation into this SOLIDWORKS sketch yet (in %s: %s). It "
                       "keeps the relations it was opened with. Undo that change, or save as a FreeCAD file."
                       % (sketch.Label, " and ".join(words))) from refusal


def _explain_dimensions(sketch, expected, original, refusal):
    """Replace the generic refusal with the plain reason when the user added a sketch dimension FreeWorks cannot
    write into this SOLIDWORKS sketch yet (unmeasured kind, or the guarded first D1).  Returns when nothing applies."""
    from .native_loose_d1_create import enabled, needs_new_d1
    from .native_loose_dim_kinds import NotMeasured, PlainRefusal, spec

    _refuse_relation_change(sketch, expected, refusal)
    extra = [(i, c) for i, c in enumerate(sketch.Constraints)
             if (c.Type, c.First, c.FirstPos, c.Second, c.SecondPos, c.Name) not in expected and c.Type in _KIND_OF.keys() | {"DistanceX"}
             and sketch.getDriving(i)]
    if not extra:
        return
    i, c = extra[0]
    first_line = (c.First, c.FirstPos, c.Second, c.SecondPos) in ((0, 1, 0, 2), (0, 0, -2000, 0))
    if c.Type == "DistanceX" or (c.Type == "Distance" and first_line):
        live_d1 = not needs_new_d1(original) if enabled() else _has_live_driver(original)
        if not live_d1 and first_line:
            raise PlainRefusal(_SWITCHED_OFF) from refusal
        kind = "second-horizontal"
    else:
        kind = _KIND_OF[c.Type]
    if kind in ("vertical", "aligned", "second-horizontal", "angle"):   # written by native_loose_dim_add in measured places
        place = (c.Type, c.First, c.FirstPos, c.Second, c.SecondPos)
        if _is_angle(c):
            if not enabled():
                raise PlainRefusal(_SWITCHED_OFF) from refusal
            raise PlainRefusal("FreeCAD can't add this angle to this SOLIDWORKS sketch yet: it adds an angle between the "
                               "first two lines of a sketch that was never dimensioned, on either side of their corner, "
                               "and this sketch or this angle is not in that state. Delete the new dimension to save "
                               "this SOLIDWORKS file.") from refusal
        if place in _FIRST_KINDS or place in _SECOND_KINDS:
            if not enabled():
                raise PlainRefusal(_SWITCHED_OFF) from refusal
            raise PlainRefusal("FreeCAD can't add this dimension to this SOLIDWORKS sketch yet: it adds one to a sketch "
                               "that was never dimensioned or that keeps its D1, and this one is in neither state. "
                               "Delete the new dimension to save this SOLIDWORKS file.") from refusal
        raise PlainRefusal("FreeCAD can add a vertical or aligned dimension to the second line of a dimension-free "
                           "SOLIDWORKS sketch, an angle between its first two lines or its second and third, a horizontal distance from its first "
                           "point to its third or a vertical one from its first point to its last, and a horizontal dimension on the "
                           "third line, a vertical one on the second line or an angle between the first two lines next to D1. This new dimension is elsewhere, "
                           "so it can't be written into the SOLIDWORKS file yet. Delete the new dimension to save this "
                           "SOLIDWORKS file.") from refusal
    try:
        spec(kind)
    except NotMeasured as plain:
        raise NotMeasured("%s Delete the new dimension to save this SOLIDWORKS file." % plain) from refusal


_DIMENSION_TYPES = {"Distance", "DistanceX", "DistanceY", "Angle", "Radius", "Diameter"}
_CIRCLE_ARC_KEPT = ("The circle and arc sketch can be saved back to SOLIDWORKS with its geometry as it was opened, "
                    "plus a diameter on the circle (its value may change, which resizes the circle about its center) "
                    "and then a radius on the arc (once saved, its value may change too, which resizes the arc about "
                    "its center). Moving its lines, circle or arc, resizing the circle or the arc without its "
                    "dimension, or adding another kind of dimension, "
                    "can't be written into the SOLIDWORKS file yet. Undo those edits, or save as a FreeCAD file.")


def _is_circle_only(sketch):
    """Three lines and a circle, no arc (runs\\sw-dims-02 C-circle-only: the tree rebuild lists line, circle, line, line)."""
    g = sketch.Geometry
    return len(g) == 4 and sum(isinstance(c, Part.Circle) for c in g) == 1 and sum(isinstance(c, Part.LineSegment) for c in g) == 3


def _circle_arc_matches(sketch, pts, radius_mm=None, arc_mm=None):
    """The circle's geometry index when the solved FreeCAD geometry matches the file's nine sketch points (m): three
    joined lines, circle center and rim, arc center and ends; else None.  radius_mm, when given, is the circle's
    radius instead of the file's (a diameter changed in FreeCAD); arc_mm, when given, the arc's (its radius changed in
    FreeCAD: same center, ends moved along their radii).  Matched by type and position, not by index:
    the tree rebuild lists them as line, circle, arc, line, line (FreeCAD 1.1.4, runs\\dimcircle-fc-01).  The same
    sketch without the arc has six points and four geometries (runs\\sw-dims-02 C-circle-only)."""
    g = sketch.Geometry
    has_arc = len(pts) == 9
    if len(pts) not in (6, 9) or len(g) != (5 if has_arc else 4) or any(sketch.getConstruction(i) for i in range(len(g))):
        return None
    lines = [i for i, c in enumerate(g) if isinstance(c, Part.LineSegment)]
    circles = [i for i, c in enumerate(g) if isinstance(c, Part.Circle)]
    arcs = [i for i, c in enumerate(g) if isinstance(c, Part.ArcOfCircle)]
    if (len(lines), len(circles), len(arcs)) != (3, 1, 1 if has_arc else 0):
        return None
    mm = lambda p: (p[0] * 1000, p[1] * 1000)
    xy = lambda v: (v.x, v.y)
    near = lambda p, q: abs(p[0] - q[0]) < 1e-7 and abs(p[1] - q[1]) < 1e-7
    same = lambda a, b, p, q: (near(a, p) and near(b, q)) or (near(a, q) and near(b, p))   # either direction
    for k in range(3):
        if sum(same(xy(g[i].StartPoint), xy(g[i].EndPoint), mm(pts[k]), mm(pts[k + 1])) for i in lines) != 1:
            return None
    if not all(isclose(v.z, 0, abs_tol=1e-8) for i in lines for v in (g[i].StartPoint, g[i].EndPoint)):
        return None
    circle = g[circles[0]]
    (cx, cy), (rx, ry) = pts[4], pts[5]
    if not has_arc:
        ok = (arc_mm is None and near(xy(circle.Center), mm(pts[4]))
              and abs(circle.Radius - (((rx - cx) ** 2 + (ry - cy) ** 2) ** 0.5 * 1000 if radius_mm is None else radius_mm)) < 1e-7)
        return circles[0] if ok else None
    arc = g[arcs[0]]
    if arc_mm is not None:
        (ax, ay), (sx, sy) = pts[6], pts[7]
        k = arc_mm / 1000 / ((sx - ax) ** 2 + (sy - ay) ** 2) ** 0.5
        pts = list(pts[:7]) + [(ax + (x - ax) * k, ay + (y - ay) * k) for x, y in pts[7:9]]
    if not (near(xy(circle.Center), mm(pts[4]))
            and abs(circle.Radius - (((rx - cx) ** 2 + (ry - cy) ** 2) ** 0.5 * 1000 if radius_mm is None else radius_mm)) < 1e-7
            and near(xy(arc.Center), mm(pts[6]))
            and same(xy(arc.StartPoint), xy(arc.EndPoint), mm(pts[7]), mm(pts[8]))):
        return None
    return circles[0]


def _require_circle_relations(sketch):
    """The circle sketch's relations as opened: the two coincident joins of its three lines and the horizontal
    relation (FreeCAD 1.1.4 tree rebuild of runs\\sw-dims-01 C-circle-arc / sw-dims-02 C-circle-only).  Without this,
    a relation deleted or added in FreeCAD (Horizontal, Coincident, Block, ...) was left out of the saved file without
    a word: the circle writers keep the file's own relations."""
    from .native_loose_dim_kinds import PlainRefusal
    lines = {i for i, g in enumerate(sketch.Geometry) if isinstance(g, Part.LineSegment)}
    rel = [(i, c) for i, c in enumerate(sketch.Constraints) if c.Type not in _DIMENSION_TYPES]
    ok = (sorted(c.Type for _, c in rel) == ["Coincident", "Coincident", "Horizontal"]
          and all(c.First in lines and (c.Type == "Horizontal" or c.Second in lines) and sketch.getActive(i)
                  for i, c in rel))
    if not ok:
        raise PlainRefusal("%s keeps its relations as they were opened (the two coincident joins of its lines and "
                           "the horizontal relation). Deleting a relation or adding one (it now has: %s) can't be written "
                           "into the SOLIDWORKS file yet. Undo that change, or save as a FreeCAD file."
                           % (sketch.Label, ", ".join(sorted(c.Type for _, c in rel)) or "no relations left"))


def _write_circle_arc(sketch, original, *, role="XY_Plane"):
    """The measured sketch of three lines, a circle and an arc (runs\\sw-dims-01 C-circle-arc): geometry kept as
    opened, plus the diameter the user added to the circle (native_loose_dim_add.add_first_diameter), or kept as
    FreeWorks wrote it.  Guarded by the NativeD1Create option."""
    from .native_body_position import HISTORY, codecs
    from .native_counterbore_pmi import PMI
    from .native_loose_d1_create import Refused, _label, _points, enabled
    from .native_loose_dim_add import (add_first_diameter, add_radius, arc_of, circle_of, circle_values, edit_diameter,
                                       edit_radius)
    from .native_loose_dim_kinds import PlainRefusal
    from .sldtree.archive import read_names, read_scalars

    streams = {k: v.expanded for k, v in codecs()[0]["parse_archive"](original).streams.items()}
    rf = streams.get(HISTORY, b"")
    try:
        pts = _points(rf)
    except (Refused, ValueError, KeyError):
        pts = []
    require(role == "XY_Plane" and len(pts) in (6, 9) and rf.count(b"sgArcHandle") == 1
            and len(pts) == len(sketch.Geometry) + (4 if len(pts) == 9 else 2),
            "Native writeback supports the measured three-line open sketch and full ellipse")
    _require_circle_relations(sketch)
    dims = [i for i, c in enumerate(sketch.Constraints) if c.Type in _DIMENSION_TYPES and sketch.getDriving(i)]
    circles = {i for i, g in enumerate(sketch.Geometry) if isinstance(g, Part.Circle)}
    if len(pts) == 9 and any(sketch.Constraints[i].Type in ("DistanceX", "DistanceY")   # a distance to the center
                             and {(sketch.Constraints[i].First, sketch.Constraints[i].FirstPos),
                                  (sketch.Constraints[i].Second, sketch.Constraints[i].SecondPos)} & {(c, 3) for c in circles}
                             for i in dims):
        return _write_center_point(sketch, original, streams, pts, dims)
    diameter = [i for i in dims if sketch.Constraints[i].Type == "Diameter"]
    radius = [i for i in dims if sketch.Constraints[i].Type == "Radius"]
    if len(dims) != len(diameter) + len(radius) or len(diameter) > 1 or len(radius) > 1:
        raise PlainRefusal(_CIRCLE_ARC_KEPT)
    if len(pts) == 6 and radius:                 # no arc: a radius (on the circle) is not measured
        raise PlainRefusal(_CIRCLE_ARC_KEPT)
    from .native_loose_dim_add import radius_first_values
    first_radius = radius_first_values(original) if PMI in streams else None
    from .native_loose_dim_add import add_diameter_readd, deleted_diameter
    kept_radius = deleted_diameter(original) if PMI in streams else None
    if kept_radius is not None:
        # the circle's diameter deleted in SOLIDWORKS next to the arc's radius D2 (runs\sw-dims-01 C-circle-arc 04):
        # saved as it is, or with the diameter added again as SOLIDWORKS re-adds it (05); the radius kept as it is
        arc_i = next(i for i, g in enumerate(sketch.Geometry) if isinstance(g, Part.ArcOfCircle))
        require(len(radius) == 1 and sketch.Constraints[radius[0]].First == arc_i
                and sketch.Constraints[radius[0]].Name in ("", "D2")
                and abs(sketch.getDatum(radius[0]).Value - kept_radius * 1000) < 1e-7, _CIRCLE_ARC_KEPT)
        _, r = circle_of(pts)
        value_mm = sketch.getDatum(diameter[0]).Value if diameter else None
        circle = _circle_arc_matches(sketch, pts)
        require(circle is not None and (not diameter or (sketch.Constraints[diameter[0]].First == circle
                                                         and sketch.Constraints[diameter[0]].Name in ("", "D1")
                                                         and abs(value_mm - 2 * r * 1000) < 1e-7)), _CIRCLE_ARC_KEPT)
        require(sketch.Label == _label(rf), "Keep the SOLIDWORKS sketch name to save this sketch back (or save as a "
                "FreeCAD file)")
        if not diameter:
            return original
        if not enabled():
            raise PlainRefusal(_SWITCHED_OFF)
        try:
            return add_diameter_readd(original)
        except Refused as refusal:
            raise PlainRefusal(_CIRCLE_ARC_KEPT) from refusal
    if first_radius is not None or (radius and not diameter):
        return _write_first_radius(sketch, original, streams, pts, radius, diameter, first_radius)
    value_mm = sketch.getDatum(diameter[0]).Value if diameter else None
    arc_mm = sketch.getDatum(radius[0]).Value if radius else None
    resized = arc_mm is not None and abs(arc_mm - arc_of(pts)[1] * 1000) > 1e-7
    circle = _circle_arc_matches(sketch, pts, None if value_mm is None else value_mm / 2, arc_mm if resized else None)
    if circle is None or (diameter and sketch.Constraints[diameter[0]].First != circle):
        raise PlainRefusal(_CIRCLE_ARC_KEPT)
    if radius and sketch.Constraints[radius[0]].First != next(
            i for i, g in enumerate(sketch.Geometry) if isinstance(g, Part.ArcOfCircle)):
        raise PlainRefusal(_CIRCLE_ARC_KEPT)
    require(sketch.Label == _label(rf), "Keep the SOLIDWORKS sketch name to save this sketch back (or save as a FreeCAD file)")
    _, r = circle_of(pts)
    stored = circle_values(original) if PMI in streams else None
    if PMI in streams and stored is None and not dims:   # its dimensions all deleted in SOLIDWORKS (sw-dims-02 03), unchanged
        return original
    if PMI in streams:
        require(stored is not None and diameter and ("D2" in stored) <= bool(radius), _CIRCLE_ARC_KEPT)
    elif not diameter:
        return original
    same_d1 = stored is not None and abs(value_mm - stored["D1"] * 1000) < 1e-7
    # the arc resized by its radius: only once that radius is in the file (runs\sw-dims-03 R-arc-resize)
    require(not resized or (stored is not None and "D2" in stored), _CIRCLE_ARC_KEPT)
    if stored is not None and same_d1 and ("D2" in stored) == bool(radius) and not resized:
        return original
    if not enabled():
        raise PlainRefusal(_SWITCHED_OFF)
    require(sketch.Constraints[diameter[0]].Name in ("", "D1")
            and (not radius or sketch.Constraints[radius[0]].Name in ("", "D2")), _CIRCLE_ARC_KEPT)
    try:
        written = original if stored is not None else add_first_diameter(original)
        if not (abs(value_mm - 2 * r * 1000) < 1e-7 and stored is None) and not same_d1:
            written = edit_diameter(written, value_mm)     # also next to the radius (runs\sw-dims-03 R-then-D1-edit)
        if resized:
            written = edit_radius(written, arc_mm)
        return add_radius(written) if radius and not (stored and "D2" in stored) else written
    except Refused as refusal:
        raise PlainRefusal(_CIRCLE_ARC_KEPT) from refusal


_CENTER_KEPT = ("FreeCAD can save one horizontal or vertical distance from the first point of this circle and arc "
                "sketch to the circle's center, added to the sketch as SOLIDWORKS opened it, with nothing moved. "
                "Changing that distance (which moves the sketch), another dimension next to it, or a distance "
                "between other points, can't be written into the SOLIDWORKS file yet. Undo those edits, or save as a "
                "FreeCAD file.")


def _center_point_form(sketch, pts, c):
    """("hor-center" | "vert-center", measured mm) when constraint c is FreeCAD's horizontal / vertical distance
    between the sketch's first point (its first line's start) and the circle's center, with the geometry as opened."""
    circle = _circle_arc_matches(sketch, pts)
    if circle is None or c.Type not in ("DistanceX", "DistanceY"):
        return None
    first = next((i for i, g in enumerate(sketch.Geometry) if isinstance(g, Part.LineSegment)
                  and abs(g.StartPoint.x - pts[0][0] * 1000) < 1e-7 and abs(g.StartPoint.y - pts[0][1] * 1000) < 1e-7),
                 None)
    if first is None or {(c.First, c.FirstPos), (c.Second, c.SecondPos)} != {(first, 1), (circle, 3)}:
        return None
    axis = 0 if c.Type == "DistanceX" else 1
    return ("hor-center" if axis == 0 else "vert-center"), abs(pts[4][axis] - pts[0][axis]) * 1000


def _write_center_point(sketch, original, streams, pts, dims):
    """The circle and arc sketch with the distance from its first point to the circle's center (sw-dims-05
    P-hor-center / P-vert-center): added in FreeCAD to a never-dimensioned file (native_loose_dim_add.add_point_dim),
    or kept as it is in a file that has it.  Its value can't change yet (that moves the sketch)."""
    from .native_body_position import HISTORY
    from .native_counterbore_pmi import PMI
    from .native_loose_d1_create import Refused, _label, enabled
    from .native_loose_dim_add import add_point_dim, center_point_values
    from .native_loose_dim_kinds import PlainRefusal
    if len(dims) != 1:
        raise PlainRefusal(_CENTER_KEPT)
    i, = dims
    c = sketch.Constraints[i]
    form = _center_point_form(sketch, pts, c)
    if form is None or abs(abs(sketch.getDatum(i).Value) - form[1]) >= 1e-7 or c.Name not in ("", "D1"):
        raise PlainRefusal(_CENTER_KEPT)
    kind, _ = form
    require(sketch.Label == _label(streams[HISTORY]),
            "Keep the SOLIDWORKS sketch name to save this sketch back (or save as a FreeCAD file)")
    if PMI in streams:
        stored = center_point_values(original)
        if stored is None or stored["D1"][0] != kind:
            raise PlainRefusal(_CENTER_KEPT)
        return original
    if not enabled():
        raise PlainRefusal(_SWITCHED_OFF)
    try:
        return add_point_dim(original, kind)
    except Refused as refusal:
        raise PlainRefusal(_CENTER_KEPT) from refusal


def _write_first_radius(sketch, original, streams, pts, radius, diameter, stored):
    """The arc's radius as the sketch's first dimension D1 (runs\\sw-dims-02 R-arc-first), and the circle's diameter
    D2 after it (CR-both): the radius added (native_loose_dim_add.add_first_radius), the diameter added next to it
    (add_diameter_after_radius), the radius's value changed (edit_radius: the arc resized about its center), or kept
    as it is.  The circle keeps its size; deleting either dimension is not measured.  stored: radius_first_values
    of the file (None for a never-dimensioned one)."""
    from .native_counterbore_pmi import PMI
    from .native_loose_d1_create import Refused, _label, enabled
    from .native_loose_dim_add import (add_diameter_after_radius, add_first_radius, add_radius_readd, arc_of, circle_of,
                                       edit_radius, retired_radius)
    from .native_loose_dim_kinds import PlainRefusal
    from .native_body_position import HISTORY
    # the radius deleted in SOLIDWORKS (or here) and added again: re-added after its retired record (R-arc-first 04)
    readd = PMI in streams and stored is None and bool(radius) and not diameter and retired_radius(original)
    require(radius and (PMI not in streams or stored is not None or readd)
            and (stored is None or "D2" not in stored or diameter)
            and (stored is not None or not diameter), _CIRCLE_ARC_KEPT)
    arc_mm = sketch.getDatum(radius[0]).Value
    _, arc_r = arc_of(pts)
    resized = abs(arc_mm - arc_r * 1000) > 1e-7
    arc_index = next(i for i, g in enumerate(sketch.Geometry) if isinstance(g, Part.ArcOfCircle))
    circle = _circle_arc_matches(sketch, pts, None, arc_mm if resized else None)
    if circle is None or sketch.Constraints[radius[0]].First != arc_index:
        raise PlainRefusal(_CIRCLE_ARC_KEPT)
    if diameter:
        # the circle keeps its size: changing the diameter next to a first radius is not measured
        require(sketch.Constraints[diameter[0]].First == circle
                and abs(sketch.getDatum(diameter[0]).Value - 2 * circle_of(pts)[1] * 1000) < 1e-7, _CIRCLE_ARC_KEPT)
    require(sketch.Label == _label(streams[HISTORY]),
            "Keep the SOLIDWORKS sketch name to save this sketch back (or save as a FreeCAD file)")
    add_diameter = bool(diameter) and "D2" not in stored if stored is not None else False
    if stored is not None and not resized and not add_diameter:
        return original
    if not enabled():
        raise PlainRefusal(_SWITCHED_OFF)
    require(sketch.Constraints[radius[0]].Name in ("", "D1")
            and (not diameter or sketch.Constraints[diameter[0]].Name in ("", "D2")), _CIRCLE_ARC_KEPT)
    try:
        written = original if stored is not None else add_radius_readd(original) if readd else add_first_radius(original)
        if add_diameter:
            written = add_diameter_after_radius(written)
        return edit_radius(written, arc_mm) if resized else written
    except Refused as refusal:
        raise PlainRefusal(_CIRCLE_ARC_KEPT) from refusal


def restore_circle_diameter(sketch, original, missing=None):
    """On open: the diameter FreeWorks added to the circle of the measured circle and arc sketch, and the radius it
    added to the arc after it, as FreeCAD's Diameter / Radius constraints named D1 / D2 (when the tree rebuild did
    not bind them).  Each must leave the sketch where it is.  Returns the names restored."""
    import Sketcher
    from .native_body_position import HISTORY, codecs
    from .native_loose_d1_create import Refused, _points
    from .native_loose_dim_add import circle_values, radius_first_values
    try:
        rf = {k: v.expanded for k, v in codecs()[0]["parse_archive"](original).streams.items()}[HISTORY]
        pts = _points(rf)
        values = circle_values(original)
    except (Refused, KeyError, ValueError):
        return []
    missing = [] if missing is None else missing
    circle = _circle_arc_matches(sketch, pts)
    first_radius = radius_first_values(original) if values is None else None
    if values is None and first_radius is None:
        from .native_loose_dim_add import deleted_diameter
        kept = deleted_diameter(original)      # the diameter deleted next to the radius D2 (C-circle-arc 04)
        if kept is not None:
            values = {"D2": kept}
    if values is None and first_radius is None:
        return _restore_center_point(sketch, original, pts, circle, missing)
    if circle is None:
        missing.extend(n for n in ("D1", "D2") if n in (values or first_radius))
        return []
    arc = next((i for i, g in enumerate(sketch.Geometry) if isinstance(g, Part.ArcOfCircle)), None)
    # the circle's diameter D1 and the arc's radius D2 after it, or the arc's radius alone as D1 (R-arc-first)
    wanted = ((("D1", "Diameter", circle), ("D2", "Radius", arc)) if values is not None
              else (("D1", "Radius", arc), ("D2", "Diameter", circle)))
    values = values if values is not None else first_radius
    restored = []
    for name, kind, geo in wanted:
        if name not in values:
            continue
        present = [i for i, c in enumerate(sketch.Constraints) if c.Type in ("Diameter", "Radius") and c.First == geo]
        if present:
            if sketch.Constraints[present[0]].Name != name:
                sketch.renameConstraint(present[0], name)
            continue
        index = sketch.addConstraint(Sketcher.Constraint(kind, geo, values[name] * 1000))
        if sketch.solve() == 0 and _circle_arc_matches(sketch, pts) == circle:
            sketch.renameConstraint(index, name)
            restored.append(name)
        else:
            sketch.delConstraint(index)
            sketch.solve()
            missing.append(name)
    if any(kind == "Radius" and name in values and name not in missing for name, kind, _ in wanted):
        keep_arc_center(sketch)
    return restored


def _restore_center_point(sketch, original, pts, circle, missing):
    """On open: the distance from the first point to the circle's center (center_point_values) as FreeCAD's
    DistanceX / DistanceY named D1, when the tree rebuild did not bind it; it must leave the sketch where it is."""
    import Sketcher
    from .native_loose_dim_add import center_point_values
    stored = center_point_values(original)
    if stored is None:
        return []
    kind, value = stored["D1"]
    if circle is None:
        missing.append("D1")
        return []
    for i, c in enumerate(sketch.Constraints):
        if _center_point_form(sketch, pts, c) is not None:
            if c.Name != "D1":
                sketch.renameConstraint(i, "D1")
            return []
    first = next(i for i, g in enumerate(sketch.Geometry) if isinstance(g, Part.LineSegment)
                 and abs(g.StartPoint.x - pts[0][0] * 1000) < 1e-7 and abs(g.StartPoint.y - pts[0][1] * 1000) < 1e-7)
    index = sketch.addConstraint(Sketcher.Constraint("DistanceX" if kind == "hor-center" else "DistanceY",
                                                     first, 1, circle, 3, value * 1000))
    if sketch.solve() == 0 and _circle_arc_matches(sketch, pts) == circle:
        sketch.renameConstraint(index, "D1")
        return ["D1"]
    sketch.delConstraint(index)
    sketch.solve()
    missing.append("D1")
    return []


class _ArcCenterKeeper:
    """SOLIDWORKS keeps an arc's center when its radius changes; FreeCAD's solver may move the center too (shrinking
    the measured arc from R5 to R4 moved it 0.8 mm, FreeCAD 1.1.4).  After a solve that changed the arc's radius and
    moved its center, the center is put back with a temporary lock (two distances to the origin, removed again), so
    the sketch stays one SOLIDWORKS can hold and Save As can write (native_loose_dim_add.edit_radius)."""

    def __init__(self, sketch):
        self.doc, self.name, self.busy = sketch.Document.Name, sketch.Name, False
        self.last = self._arc(sketch)

    def _sketch(self):
        doc = App.listDocuments().get(self.doc)
        return doc.getObject(self.name) if doc is not None else None

    @staticmethod
    def _arc(sketch):
        arcs = [(i, g) for i, g in enumerate(sketch.Geometry) if isinstance(g, Part.ArcOfCircle)]
        if len(arcs) != 1:
            return None
        i, a = arcs[0]
        return i, a.Center.x, a.Center.y, a.Radius

    def slotChangedObject(self, obj, prop):
        if self.busy or prop != "Geometry" or getattr(obj, "Name", None) != self.name \
                or getattr(getattr(obj, "Document", None), "Name", None) != self.doc:
            return
        now, last = self._arc(obj), self.last
        if now is None or last is None or now[0] != last[0]:
            self.last = now
            return
        i, cx, cy, r = now
        if abs(r - last[3]) > 1e-9 and (abs(cx - last[1]) > 1e-9 or abs(cy - last[2]) > 1e-9):
            self.recenter(obj, i, last[1], last[2])
        self.last = self._arc(obj)

    def recenter(self, sketch, arc, cx, cy):
        import Sketcher
        self.busy = True
        try:
            n = len(sketch.Constraints)
            sketch.addConstraint([Sketcher.Constraint("DistanceX", -1, 1, arc, 3, cx),
                                  Sketcher.Constraint("DistanceY", -1, 1, arc, 3, cy)])
            sketch.solve()
            sketch.delConstraint(n + 1)
            sketch.delConstraint(n)
            sketch.solve()
        finally:
            self.busy = False

    def slotDeletedDocument(self, doc):
        if doc.Name == self.doc:
            _KEEPERS.pop((self.doc, self.name), None)
            App.removeDocumentObserver(self)


_KEEPERS = {}


def keep_arc_center(sketch):
    """Watch this sketch (a native circle and arc sketch whose radius D2 came from the file): see _ArcCenterKeeper."""
    doc = getattr(sketch, "Document", None)
    if doc is None or not hasattr(App, "addDocumentObserver"):      # not a document object (tests)
        return None
    key = (doc.Name, sketch.Name)
    if key not in _KEEPERS:
        _KEEPERS[key] = _ArcCenterKeeper(sketch)
        App.addDocumentObserver(_KEEPERS[key])
    return _KEEPERS[key]


def _has_live_driver(original):
    from struct import unpack_from
    from .native_body_position import HISTORY, codecs
    from .sldtree.archive import read_names, read_scalars

    rf = {k: v.expanded for k, v in codecs()[0]["parse_archive"](original).streams.items()}.get(HISTORY, b"")
    return any(unpack_from("<I", rf, s.offset + 35)[0] != 0x10002 for s in read_scalars(rf, read_names(rf), sw_version=17000))


def ellipse_edit(sketch, *, fresh=False):
    """Recover the retained native dimension kind and both actual axis lengths."""
    ellipse, axis = sketch.Geometry
    internal_type = sketch.GeometryFacadeList[1].InternalType
    require(isinstance(ellipse, Part.Ellipse) and not sketch.getConstruction(0)
            and isinstance(axis, Part.LineSegment) and sketch.getConstruction(1)
            and internal_type in ("EllipseMajorDiameter", "EllipseMinorDiameter"),
            "Retain the ellipse and its native major- or minor-axis alignment")
    major = internal_type == "EllipseMajorDiameter"
    require(abs(ellipse.XAxis.z) < 1e-8 and abs(ellipse.YAxis.z) < 1e-8
            and isclose(ellipse.XAxis.cross(ellipse.YAxis).z, 1.0, abs_tol=1e-8)
            and abs(ellipse.Center.z) < 1e-8,
            "The ellipse must retain its counterclockwise XY orientation")
    direction = ellipse.XAxis if major else ellipse.YAxis
    radius = ellipse.MajorRadius if major else ellipse.MinorRadius
    require((axis.StartPoint-(ellipse.Center + direction*radius)).Length < 1e-7
            and (axis.EndPoint-(ellipse.Center - direction*radius)).Length < 1e-7,
            "The ellipse helper must join its original opposite apices")
    constraints = sketch.Constraints
    alignment = ("InternalAlignment", 1, 0, 0, 0)
    fields = [(c.Type, c.First, c.FirstPos, c.Second, c.SecondPos) for c in constraints]
    require(len(fields) == 2 and fields.count(alignment) == 1 and not constraints[fields.index(alignment)].Name,
            "Retain the original ellipse alignment and one driving dimension")
    driver = 1-fields.index(alignment)
    allowed_names = ("", "D1") if fresh else ("D1",)
    require(sketch.getDriving(driver) and constraints[driver].Name in allowed_names,
            "The original ellipse dimension must remain driving")
    mode = None
    field = fields[driver]
    if major and field == ("DistanceX", 0, 3, 1, 1):
        mode = "center-x"
    elif not fresh and major and field == ("DistanceY", 0, 3, 1, 1):
        mode = "center-y"
    elif major and field == ("DistanceX", 1, 2, 1, 1):
        mode = "major-x"
    elif not major and field == ("DistanceY", 1, 2, 1, 1):
        mode = "minor-y"
    elif field in (("Distance", 1, 0, -2000, 0), ("Distance", 1, 2, 1, 1), ("Distance", 1, 1, 1, 2)):
        mode = "major-distance" if major else "minor-distance"
    require(mode is not None, "The ellipse dimension must measure its original apices")
    return ellipse, mode, sketch.getDatum(driver).Value


def _write_ellipse(sketch, original, *, role="XY_Plane"):
    from .native_loose_ellipse import rewrite_archive

    ellipse, mode, value = ellipse_edit(sketch)
    require(mode!="center-y" or role=="YZ_Plane","Unsupported native vertical ellipse datum")
    return rewrite_archive(original, center_mm=(ellipse.Center.x, ellipse.Center.y),
                           major_mm=ellipse.MajorRadius, minor_mm=ellipse.MinorRadius,
                           dimension_mm=value, sketch_name=sketch.Label, mode=mode,
                           axis=(ellipse.XAxis.x, ellipse.XAxis.y),role=role)
