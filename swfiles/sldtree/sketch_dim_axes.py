# SPDX-License-Identifier: LGPL-2.1-or-later
"""Sketch dimensions the rebuilder can turn into named FreeCAD constraints (option NativeSketchDimImport).

The rebuilder adds DistanceX/DistanceY to a four-line rectangle only for dimensions with an "axis", and a
Radius/Diameter to a single circle only for the one dimension with a bool "driving". normalize sets both only
from a scalar's linear_axis/radial_driving, which many files do not give (41-sketch-dims: D1@Sketch1 40 and
D2@Sketch1 30 arrive with type 2 and no axis, D1@Sketch2 "<MOD-DIAM>10" with no driving), so those sketches
import with no dimensions at all.

From the file alone, with the option on:
- a sketch of exactly four non-construction lines, two along sketch x and two along y (a rectangle): a
  length dimension (type 2, no axis yet) whose value is the x span and not the y span gets axis "x", the
  other way round "y". A square, where both spans are equal, is left alone. Both dimensions must find an
  axis, and they must not share one.
- a sketch of one full circle and one dimension: a "<MOD-DIAM>" value equal to the diameter, or a plain
  value equal to the radius, is driving.
Marked "axis_from_geometry" / "driving_from_geometry". The rebuilder keeps a constraint only when the
sketch solves and no point moves, and renames it to the SOLIDWORKS name (D1, D2).

Older files keep many dimensions only as their text ("58", "<MOD-DIAM>2.5", no system_value). The value is then
read from the text and used only when it equals the geometry (1e-6 mm): a rounded or inch text never matches,
so nothing is guessed. Any other sketch of lines and arcs (0.5.1): each linear dimension is matched to the one
distance between two point levels along a sketch axis, with the same rule as the save side
(native_sketch_dim.find_edit: line ends, circle centres, arc centres, construction line ends and the origin;
at least one end a line end or circle centre), and each diameter/radius to the one circle/arc of that size.
A dimension that fits none or more than one is left out. The records go to sketch["native_text_dimensions"]
for the rebuilder (DistanceX/DistanceY between two points, Diameter, Radius), with the same keep-or-drop check.
"""

from __future__ import annotations

OPTION = "NativeSketchDimImport"
_TOL = 1e-6        # mm


def enabled() -> bool:
    try:
        from .. import params
        return params().GetBool(OPTION, False)
    except Exception:
        return False


def _text_value(dim):
    """(kind, mm) from a dimension's text when the file keeps no value: "58" linear, "<MOD-DIAM>2.5" diameter,
    "R3" radius. None for anything else (angles, tolerances, linked text)."""
    text = str(dim.get("text") or "").strip()
    kind = "linear"
    if text.startswith("<MOD-DIAM>"):
        kind, text = "diameter", text[len("<MOD-DIAM>"):]
    elif text.startswith("R"):
        kind, text = "radius", text[1:]
    try:
        value = float(text)
    except ValueError:
        return None
    return (kind, value) if value > 0 and value == value and value != float("inf") else None


def _keep_text_value(dim):
    """A text-only dimension the rebuilder will use: it reads system_value (metres), so the text's value goes there."""
    if not isinstance(dim.get("system_value"), (int, float)):
        found = _text_value(dim)
        if found is not None:
            dim["system_value"] = found[1] / 1000.0


def _value(dim):
    value = dim.get("system_value")
    if isinstance(value, (int, float)):
        return value * 1000.0
    found = _text_value(dim)
    if found is not None:
        dim["value_from_text"] = True
        return found[1]
    return None


def _rectangle(sketch):
    lines = [s for s in sketch.get("segments") or () if not s.get("construction")]
    if len(lines) != 4 or any(s.get("kind") != "line" for s in lines):
        return None
    spans = {"x": set(), "y": set()}
    for s in lines:
        (x0, y0), (x1, y1) = s["start"][:2], s["end"][:2]
        if abs(y1 - y0) <= _TOL and abs(x1 - x0) > _TOL:
            spans["x"].add(round(abs(x1 - x0), 6))
        elif abs(x1 - x0) <= _TOL and abs(y1 - y0) > _TOL:
            spans["y"].add(round(abs(y1 - y0), 6))
        else:
            return None
    if len(spans["x"]) != 1 or len(spans["y"]) != 1:
        return None
    return spans["x"].pop(), spans["y"].pop()


def _rectangle_axes(sketch) -> list[str]:
    spans = _rectangle(sketch)
    dims = sketch.get("dimensions") or []
    if spans is None or not dims or any(d.get("axis") for d in dims):
        return []
    width, height = spans
    if abs(width - height) <= _TOL:
        return []
    found = []
    for dim in dims:
        value = _value(dim)
        kind_ok = dim.get("type") == 2 or (dim.get("type") is None and dim.get("value_from_text"))
        if not kind_ok or value is None or str(dim.get("text", "")).startswith(("<MOD-DIAM>", "R")):
            return []
        on_x, on_y = abs(value - width) <= _TOL, abs(value - height) <= _TOL
        if on_x == on_y:
            return []
        found.append((dim, "x" if on_x else "y"))
    if sorted(axis for _dim, axis in found) != ["x", "y"]:
        return []
    for dim, axis in found:
        _keep_text_value(dim)
        dim["axis"] = axis
        dim.setdefault("driving", True)
        dim["axis_from_geometry"] = True
    return [dim["name"] for dim, _axis in found]


def _circle_driving(sketch) -> list[str]:
    curves = [s for s in sketch.get("segments") or () if not s.get("construction")]
    dims = sketch.get("dimensions") or []
    if len(curves) != 1 or len(dims) != 1 or curves[0].get("kind") != "arc" or not curves[0].get("full_circle"):
        return []
    dim = dims[0]
    if type(dim.get("driving")) is bool:
        return []
    value, radius = _value(dim), curves[0].get("radius")
    if value is None or not isinstance(radius, (int, float)):
        return []
    text = str(dim.get("text", ""))
    if text.startswith("<MOD-DIAM>"):
        ok = abs(value - 2 * radius) <= _TOL
    else:
        ok = abs(value - radius) <= _TOL
    if not ok:
        return []
    _keep_text_value(dim)
    dim["driving"] = True
    dim["driving_from_geometry"] = True
    return [dim["name"]]


_ROUND = 9


def _short(name):
    return str(name).split("@", 1)[0]


def _levels(sketch):
    """Per sketch axis: {level: (segment index, point)} of the points a dimension may end on, and the set of levels
    that can move (line ends, circle centres). The same anchors as native_sketch_dim.find_edit."""
    segs = sketch.get("segments") or []
    real = [g for g in segs if not g.get("construction")]
    if not real or any(g.get("kind") not in ("line", "arc") for g in real):
        return None
    if any("index" not in g for g in segs):
        return None        # a record without segment indices (not from the reader): nothing to tie a dimension to
    out = []
    for axis in (0, 1):
        anchors, edges = {}, set()
        def put(level, where, edge):
            key = round(level, _ROUND)
            if edge:
                edges.add(key)
            anchors.setdefault(key, where)     # the first found: line ends and circle centres come first
        for g in real:
            if g.get("kind") == "line":
                put(g["start"][axis], (g["index"], 1), True)
                put(g["end"][axis], (g["index"], 2), True)
            elif g.get("full_circle"):
                put(g["center"][axis], (g["index"], 3), True)
        for g in segs:      # arc centres and construction circles' centres (a bolt circle) may anchor a dimension
            if g.get("kind") == "arc" and (g.get("construction") or not g.get("full_circle")):
                put(g["center"][axis], (g["index"], 3), False)
        for g in segs:
            if g.get("construction") and g.get("kind") == "line":
                put(g["start"][axis], (g["index"], 1), False)
                put(g["end"][axis], (g["index"], 2), False)
        anchors.setdefault(0.0, "origin")
        out.append((anchors, edges))
    return out


def _linear(levels, value):
    found = []
    for axis, (anchors, edges) in enumerate(levels):
        keys = sorted(anchors)
        for i, low in enumerate(keys):
            for high in keys[i + 1:]:
                if (low in edges or high in edges) and abs((high - low) - value) <= _TOL:
                    found.append((axis, low, high))
    return found[0] if len(found) == 1 else None


def _point(where):
    return "origin" if where == "origin" else [where[0], where[1]]


def _text_dimensions(sketch) -> list[str]:
    """0.5.1: position dimensions and sizes of any line/arc sketch, from their value or (older files) text."""
    dims = sketch.get("dimensions") or []
    if not dims or sketch.get("native_text_dimensions") or any(
            k.startswith("native_") and ("dimension" in k or "driver" in k) for k in sketch):
        return []
    if any(d.get("axis") or type(d.get("driving")) is bool for d in dims):
        return []
    levels = _levels(sketch)
    if levels is None:
        return []
    circles = [g for g in sketch.get("segments") or () if g.get("kind") == "arc"]     # a bolt circle is construction
    records, done = [], []
    for dim in dims:
        stored = dim.get("system_value")
        found = _text_value(dim)
        if found is None:
            continue
        kind, value = found
        if isinstance(stored, (int, float)):
            value = stored * 1000.0
        if kind == "linear":
            hit = _linear(levels, value)
            if hit is None:
                continue
            axis, low, high = hit
            anchors = levels[axis][0]
            records.append({"name": _short(dim["name"]), "kind": ("DistanceX", "DistanceY")[axis],
                            "a": _point(anchors[low]), "b": _point(anchors[high]), "value": high - low})
        else:
            size = value / 2.0 if kind == "diameter" else value
            fits = [g for g in circles if isinstance(g.get("radius"), (int, float)) and abs(g["radius"] - size) <= _TOL
                    and (kind == "radius" or g.get("full_circle"))]
            if len(fits) != 1:
                continue
            records.append({"name": _short(dim["name"]), "kind": "Diameter" if kind == "diameter" else "Radius",
                            "a": [fits[0]["index"], 0], "b": None, "value": value})
        dim["from_geometry"] = True
        done.append(dim["name"])
    if records and not sketch.get("relations"):
        records = _centre_ties(sketch) + records
    if records:
        sketch["native_text_dimensions"] = records
    return done


def _centre_ties(sketch):
    """Older files keep no relations. A hole circle whose centre sits exactly on a construction line's end was
    tied there in SOLIDWORKS (bolt-pattern guide lines): Coincident records for those, so a dimension on the
    centre moves the guide line with it. Placed before the dimensions."""
    segs = sketch.get("segments") or []
    guides = [g for g in segs if g.get("construction") and g.get("kind") == "line"]
    out = []
    for g in segs:
        if g.get("construction") or g.get("kind") != "arc" or not g.get("full_circle"):
            continue
        c = g.get("center") or ()
        for line in guides:
            for pos, key in ((1, "start"), (2, "end")):
                p = line.get(key) or ()
                if len(c) >= 2 and len(p) >= 2 and abs(c[0] - p[0]) <= 1e-9 and abs(c[1] - p[1]) <= 1e-9:
                    out.append({"name": None, "kind": "Coincident", "a": [g["index"], 3], "b": [line["index"], pos],
                                "value": 0.0})
    return out


def annotate(tree: dict) -> list[str]:
    done = []
    for item in tree.get("features") or ():
        sketch = item.get("sketch")
        if item.get("type") != "ProfileFeature" or not isinstance(sketch, dict):
            continue
        done += _rectangle_axes(sketch) or _circle_driving(sketch) or _text_dimensions(sketch)
    return done


__all__ = ["OPTION", "annotate", "enabled"]
