# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As .SLDPRT, without SOLIDWORKS, of an imported part whose only change is one linear dimension of a line
sketch, or one circle's diameter (native_sketch_dia), under an Extruded Boss/Cut. Off unless the preference
NativeSketchDimSave is set (post-0.5.0 trial).

native_sketch_dim writes the file; this module decides when it may, and checks the written solid against the solid
FreeCAD rebuilt, so the saved part is the one on screen (that check also picks which side of the sketch moved). The
edit is recognised as: exactly one fingerprint row changed, it is a sketch with its SOLIDWORKS name as Label, and
exactly one of its named dimensions (D1, D2, ... as the import names them) now differs from the file."""
import os

from . import native_sketch_dim as sketchdim
from .native_pad_stretch_save import _values, changed_rows, features_mm, publish, source_bytes


class NotThisEdit(sketchdim.Refused):
    """The change is something other than one sketch dimension."""


def enabled():
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("NativeSketchDimSave", False)
    except Exception:
        return False


def _value(constraint):
    v = getattr(constraint, "Value", None)
    return float(getattr(v, "Value", v)) if v is not None else None


def sketch_edit(body, data):
    """(sketch object, SOLIDWORKS sketch name, dimension name, new value in metres, constraint index)."""
    from . import save_guard
    from .native_history_levels import _tree
    stored = getattr(body, "FwSourceTree", "")
    if not stored:
        raise NotThisEdit("The part was opened before FreeCAD kept its feature tree fingerprint")
    changed = changed_rows(stored, save_guard.fingerprint(body), body.Group)
    if changed is None:
        raise NotThisEdit("Features were added or deleted")
    if len(changed) != 1:
        raise NotThisEdit("%d features changed" % len(changed))
    (old_row, new_row), = changed
    old_head, _ = _values(old_row)
    new_head, _ = _values(new_row)
    if old_head != new_head or "/Sketcher::SketchObject/" not in old_head:
        raise NotThisEdit("The change is not in a sketch")
    name = old_head.split("/")[0]
    sketch = next((o for o in body.Group if getattr(o, "Name", None) == name), None)
    if sketch is None:
        raise NotThisEdit("The changed sketch is not in the Body")
    label = str(sketch.Label)
    rows = [f for f in (_tree(data) or {}).get("features", []) if f.get("name") == label]
    if len(rows) != 1 or rows[0].get("type") != "ProfileFeature":
        raise sketchdim.Refused("%s was not opened with its SOLIDWORKS sketch name" % label)
    dims = rows[0].get("dimensions") or []
    stored = {d.get("name", "").split("@")[0]: _stored(d) for d in dims}
    edits = []
    for i, c in enumerate(sketch.Constraints):
        if c.Name in stored and stored[c.Name] is not None and _value(c) is not None:
            now = _value(c) / 1000.
            if abs(now - stored[c.Name][0]) > stored[c.Name][1]:
                edits.append((c.Name, now, i))
    if not edits:
        # the import did not name the constraint (or named it otherwise): the edited constraint is the one whose
        # fingerprint row changed in its value only, and its old value names the SOLIDWORKS dimension
        old_k = [v for v in _values(old_row)[1] if v.startswith("k")]
        new_k = [v for v in _values(new_row)[1] if v.startswith("k")]
        if len(old_k) != len(new_k):
            raise NotThisEdit("Constraints of %s were added or deleted" % label)
        for a, b in zip(old_k, new_k):
            fa, fb = a.split(":"), b.split(":")
            if a == b or len(fa) != len(fb) or len(fa) < 9:
                continue
            if [x for j, x in enumerate(fa) if j != 8] != [x for j, x in enumerate(fb) if j != 8]:
                raise NotThisEdit("A constraint of %s changed more than its value" % label)
            index = int(fa[0][1:])
            try:
                old = float(fa[8]) / 1000.
            except ValueError:
                continue
            names = [n for n, v in stored.items() if v is not None and abs(old - v[0]) <= v[1]]
            if len(names) != 1:
                raise sketchdim.Refused("The edited constraint of %s matches %d of its SOLIDWORKS dimensions"
                                        % (label, len(names)))
            edits.append((names[0], _value(sketch.Constraints[index]) / 1000., index))
    if len(edits) != 1:
        raise NotThisEdit("%d dimensions of %s changed" % (len(edits), label))
    return sketch, label, edits[0][0], edits[0][1], edits[0][2], old_row


def _stored(dim):
    """(value in metres, tolerance) of a SOLIDWORKS dimension: its stored value, or its text in millimetres (older
    files keep only the text, rounded for display). None when neither reads as a length."""
    value = dim.get("system_value")
    if value is not None:
        return value, 1e-12
    text = str(dim.get("text") or "")
    if text.startswith("<MOD-DIAM>"):
        text = text[len("<MOD-DIAM>"):]
    try:
        number = float(text)
    except ValueError:
        return None
    return number / 1000., 10 ** -(len(text.partition(".")[2]) or 0) / 2000. + 1e-12


def _old_point(old_row, geo, pos):
    """(x, y) in mm of a sketch point as it was when the part was opened, from the stored fingerprint row: line
    ends (pos 1 start, 2 end), circle and arc centres (pos 3), and the sketch origin (geo -1)."""
    if geo == -1:
        return 0., 0.
    row = next((v for v in _values(old_row)[1] if v.startswith("g%d:" % geo)), None)
    if row is None or pos not in (1, 2, 3):
        return None
    kind = row.split(":(")[0].split(":", 1)[1]     # Part::GeomCircle
    points = [f for f in row.split(":")[2:] if f.startswith("(")]
    if pos == 3:        # a centre: a full circle lists Center first, an arc after its two ends
        slot = 0 if kind.endswith("GeomCircle") else 2 if kind.endswith("GeomArcOfCircle") else None
    else:
        slot = pos - 1 if kind.endswith("GeomLineSegment") else None
    if slot is None or len(points) <= slot:
        return None
    x, y, _ = (float(t) for t in points[slot].strip("()").split(","))
    return x, y


def ends(sketch, index, old_row):
    """("ends", sketch axis, ((old, new), (old, new))) in metres for the edited FreeCAD distance: where its two ends
    were when the part was opened and where FreeCAD's solver put them (it may move either end, or both)."""
    try:
        c = sketch.Constraints[index]
        if c.Type not in ("DistanceX", "DistanceY"):
            return None
        axis = 0 if c.Type == "DistanceX" else 1
        out = []
        for geo, pos in ((c.First, c.FirstPos), (c.Second, c.SecondPos)):
            old = _old_point(old_row, geo, pos)
            if old is None:
                return None
            p = sketch.getPoint(geo, pos)
            out.append((round(old[axis], 9) / 1000., round((p.x, p.y)[axis], 9) / 1000.))
        return ("ends", axis, tuple(out))
    except Exception:
        return None


def hint(sketch, index, rows, label):
    """(sketch axis, level in metres that stayed, side the moved end is on) from the edited FreeCAD constraint (its
    index): its two ends now, one of which is still where the file has it. None when the constraint does not say (the writer then guesses from the file)."""
    try:
        c = sketch.Constraints[index]
        if c.Type not in ("DistanceX", "DistanceY") or c.Second < -2000 or c.First < -2000:
            return None
        axis = 0 if c.Type == "DistanceX" else 1
        ends = []
        for geo, pos in ((c.First, c.FirstPos), (c.Second, c.SecondPos)):
            p = sketch.getPoint(geo, pos) if geo >= 0 or geo == -1 else None
            if p is None:
                return None
            ends.append(round((p.x, p.y)[axis], 9) / 1000.)
        row = [f for f in rows if f.get("name") == label][0]
        stored = {round(q[axis], 9) / 1000. for g in (row.get("sketch") or {}).get("segments") or []
                  for q in (g.get("start"), g.get("end"), g.get("center")) if q}
        stored.add(0.0)
        stay = [i for i, e in enumerate(ends) if any(abs(e - s) <= 1e-9 for s in stored)]
        if len(stay) != 1:
            return None
        here, there = ends[stay[0]], ends[1 - stay[0]]
        return (axis, here, 1 if there > here else -1)
    except Exception:
        return None


def save(doc, body, path):
    """Write the edited part next to its source's bytes. Raises sketchdim.Refused with the technical reason."""
    if not enabled():
        raise NotThisEdit("The sketch dimension writer is off (preference NativeSketchDimSave)")
    source = getattr(body, "FwSourceFile", "")
    if not source or not os.path.isfile(source) or not source.lower().endswith(".sldprt"):
        raise NotThisEdit("The part was not opened from a SOLIDWORKS part file")
    data = source_bytes(body, source)
    sketch, label, dimension, new, index, old_row = sketch_edit(body, data)
    from .native_history_levels import _tree
    diameter = getattr(sketch.Constraints[index], "Type", "") == "Diameter"
    known = None if diameter else (ends(sketch, index, old_row) or
                                   hint(sketch, index, (_tree(data) or {}).get("features", []), label))
    shape = body.Shape
    if shape.isNull() or len(shape.Solids) != 1:
        raise sketchdim.Refused("FreeCAD's rebuilt Body is not one solid")
    found = []

    def accept(solid):
        from .native_shape_match import explain
        found[:] = explain(shape, *features_mm(solid))
        return not found
    try:
        if diameter:
            from . import native_sketch_dia
            result, details = native_sketch_dia.rewrite(data, label, dimension, new, accept=accept)
        else:
            result, details = sketchdim.rewrite(data, label, dimension, new, accept=accept, hint=known)
    except sketchdim.Refused as exc:
        if found:
            raise sketchdim.Refused("%s (%s)" % (exc, "; ".join(found))) from None
        raise
    publish(result, path)
    return details
