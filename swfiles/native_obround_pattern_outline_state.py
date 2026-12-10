# SPDX-License-Identifier: LGPL-2.1-or-later
"""Bind a saved stock-sketch fingerprint to the exact four curves being exported."""
from math import cos, dist, isfinite, pi, sin

from .native_body_position import require


# The native top edge, right arc, left arc and bottom edge are FreeCAD slots 0, 1, 2 and 4.
# The through-hole occupies slot 3 and has a separate owner and persisted-state check.
_LINE = ("StartX", "StartY", "EndX", "EndY")
_ARC = ("CenterX", "CenterY", "StartAngle", "EndAngle")
_FIELDS = (_LINE, _ARC, _ARC + ("Radius",), _LINE)
_TAGS = ("LineSegment", "ArcOfCircle", "ArcOfCircle", "Circle", "LineSegment")
_ROLES = (("1", "4", "1", "2", "2"), ("1", "4", "2", "1", "1"),
          ("1", "0", "1", "1", "2"), ("1", "0", "2", "2", "1"),
          ("11", "1", "0", "-2000", "0"), ("18", "3", "0", "-2000", "0"),
          ("6", "4", "1", "4", "2"))
_TOL_MM = 1e-9


def _members(root, label):
    paths = root.findall(".//Property[@name='Geometry']/GeometryList/Geometry")
    rows = root.findall(".//Property[@name='Constraints']/ConstraintList/Constrain")
    require(len(paths) == 5 and len(rows) == 7 and label and rows[-1].get("Name") == label
            and sum(row.get("Name") == label for row in rows) == 1,
            "Expected the named driving span in the original seven-constraint stock sketch")
    for row, role in zip(rows, _ROLES):
        require(tuple(row.get(k) for k in ("Type", "First", "FirstPos", "Second", "SecondPos")) == role
                and row.get("Third") == "-2000" and row.get("ThirdPos") == "0"
                and row.get("IsDriving") == row.get("IsActive") == "1",
                "A stock sketch constraint has been rebound or disabled")
    curves = []
    for owner, tag in zip(paths, _TAGS):
        matches = owner.findall(tag)
        require(owner.get("type") == "Part::Geom" + tag and len(matches) == 1
                and owner.find("Construction") is not None and owner.find("Construction").get("value") == "0",
                "A stock geometry owner has been replaced")
        g = matches[0]
        if tag == "LineSegment":
            require(float(g.get("StartZ")) == float(g.get("EndZ")) == 0, "Expected a line in the sketch plane")
        elif tag == "ArcOfCircle":
            require(tuple(float(g.get(k)) for k in ("CenterZ", "NormalX", "NormalY", "NormalZ", "AngleXU"))
                    == (0., 0., 0., 1., 0.), "A stock arc has a different plane or parameter frame")
        curves.append(g)
    require(abs(float(rows[4].get("Value"))-5) < _TOL_MM and
            abs(float(curves[1].get("Radius"))-5) < _TOL_MM, "Expected the original 5 mm driving radius")
    return rows[-1], (curves[0], curves[1], curves[2], curves[4])


def _supports(fields, width):
    require(isinstance(width, str) and isinstance(fields, (tuple, list)) and len(fields) == len(_FIELDS)
            and all(isinstance(row, (tuple, list)) and len(row) == len(keys)
                    and all(isinstance(v, str) for v in row)
                    for row, keys in zip(fields, _FIELDS)), "Invalid original stock outline")
    top, right, left, bottom = [[float(v) for v in row] for row in fields]
    span = float(width)
    require(all(isfinite(x) for row in (top, right, left, bottom) for x in row)
            and isfinite(span) and span > 0, "Invalid stock dimensions")
    points = tuple((x, y, 0.) for x, y in (bottom[:2], bottom[2:], right[:2], top[:2], top[2:], left[:2]))
    require(abs(dist(points[0], points[1])-span) < _TOL_MM, "The lower line and driving span disagree")
    for data, radius, ends in ((right, 5., (1, 3)), (left, left[4], (4, 0))):
        x, y, start, end = data[:4]
        require(radius > 0 and 0 < end-start < 2*pi, "Expected two finite positively directed stock arcs")
        for i, angle in zip(ends, (start, end)):
            require(dist(points[i], (x+radius*cos(angle), y+radius*sin(angle), 0.)) < _TOL_MM,
                    "A persisted stock arc and its adjoining line disagree")
    return points


def capture(root, span_label):
    """Capture only validated variable fields, retaining their original XML spelling."""
    row, curves = _members(root, span_label)
    fields = [[curve.get(k) for k in keys] for curve, keys in zip(curves, _FIELDS)]
    width = row.get("Value")
    _supports(fields, width)
    return {"label": span_label, "span": width, "fields": fields}


def points_mm(source):
    """Return the six native point roles of an already captured sketch, in millimetres."""
    return _supports(source["fields"], source["span"])


def recover_canonical(source_points_mm, span_label, saved_bore, *, expected_digest, fingerprint):
    """Recover a pre-outline-marker sketch only when its complete original fingerprint agrees."""
    canonical = ((0., -5., 0.), (20., -5., 0.), (20., 0., 0.),
                 (20., 5., 0.), (0., 5., 0.), (0., 0., 0.))
    require(tuple(tuple(p) for p in source_points_mm) == canonical and isinstance(span_label, str)
            and bool(span_label), "Older FreeCAD documents require the measured original 20 mm stock outline")
    require(isinstance(expected_digest, str) and len(expected_digest) == 64
            and all(c in "0123456789abcdef" for c in expected_digest),
            "Missing original stock document fingerprint")
    require(isinstance(saved_bore, (tuple, list)) and len(saved_bore) in (4, 5)
            and all(isinstance(v, (int, float)) and isfinite(v) for v in saved_bore)
            and saved_bore[2] > 0 and abs(saved_bore[2]*2-saved_bore[3]) < _TOL_MM,
            "Invalid original bore and stock endpoint metadata")
    xml = "{:.16f}".format
    # Earlier imports stored the rounded lower StartX as either zero or minus 9e-16 mm.
    endpoints = (xml(0.), xml(-9e-16))
    if len(saved_bore) == 5:
        recorded = xml(saved_bore[4])
        require(recorded in endpoints, "Unrecognized original stock lower endpoint")
        endpoints = (recorded,)
    for start in endpoints:
        fields = [[xml(v) for v in row] for row in
                  ((20., 5., 0., 5.), (20., 0., 1.5*pi, 2.5*pi),
                   (0., 0., .5*pi, 1.5*pi, 5.), (0., -5., 20., -5.))]
        fields[-1][0] = start
        source = {"label": span_label, "span": xml(20.), "fields": fields}
        if fingerprint(source) == expected_digest:
            return source
    raise ValueError("The full historical stock fingerprint differs from the recovered original outline")


def restore(root, source, *, points, span_mm):
    """Check the writer's six live points, then restore the original state for fingerprinting."""
    live = capture(root, source["label"])
    actual = points_mm(live)
    require(len(points) == 6 and all(len(p) == 3 and dist(a, p) < _TOL_MM for a, p in zip(actual, points))
            and abs(float(live["span"])-span_mm) < _TOL_MM,
            "The persisted stock sketch differs from the geometry being exported")
    points_mm(source)
    row, curves = _members(root, source["label"])
    row.set("Value", source["span"])
    for curve, keys, values in zip(curves, _FIELDS, source["fields"]):
        for k, value in zip(keys, values):
            curve.set(k, value)

