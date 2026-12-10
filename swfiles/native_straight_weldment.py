# SPDX-License-Identifier: LGPL-2.1-or-later
"""Reconstruct one native straight structural member with an embedded ISO tube."""

from hashlib import sha256
from math import isclose, isfinite
from pathlib import Path
from struct import error as StructError, unpack_from

from .native_supporting_formats.iso_pipe_profile import require
from .native_supporting_formats.iso_tube_geometry import Tube, add_geometry, validate_sketch
from .native_supporting_formats.iso_tube_profile import valid_section
from .sldtree.archive import read_names
from .sldtree.container import read_streams
from .sldtree.keywords import read_history
from .sldtree.legacy_markers import _curve_fields, _record_fields, _record_heads
from .sldtree.selected_contour_records import declaration


HISTORY = "Contents/Config-0-ResolvedFeatures"
MARKER = "FreeWorksNativeStraightWeldmentSha256"
METADATA_TYPES = {
    "Ambient", "Annotations", "Comments", "Cut list", "Cut-List-Item", "Design Binder",
    "Directional", "Equations", "Exploded Views", "Favorites", "History", "Lights and Cameras",
    "Markups", "Notes", "Origin", "Plane", "Quantity", "SOLIDWORKS Materials", "Selection Sets",
    "Sensors", "Surface Bodies",
}
FEATURES = {26: "Sketch", 27: "Weldment", 29: "Sketch", 31: "Structural Member"}


def rail_endpoint(history, names, member):
    path = next((row for row in names if row.object_id == 26 and row.value == "3DSketch1"), None)
    require(path is not None, "Expected the native 3D structural member path")
    path_type = declaration("mo3DProfileFeature_c")
    member_type = declaration("moWeldMemberFeat_c")
    require(history[path.offset - len(path_type):path.offset] == path_type
            and history[member.offset - len(member_type):member.offset] == member_type,
            "The native weldment objects have unexpected declarations")
    heads = [at for at in _record_heads(history) if path.offset < at < member.offset]
    require(len(heads) == 3 and unpack_from("<I", history, heads[0] - 14)[0] == 2,
            "Expected two point handles and one segment in the 3D path")
    points = []
    endpoint = None
    for head in heads[:2]:
        fields = _record_fields(history, head)
        require(fields is not None, "The structural path point has no coordinates")
        mask, x, y, z, flags = unpack_from("<H3dI", history, fields)
        require(mask == 14 and flags == 65536 and x == 0 and y == 0 and isfinite(z),
                "The supported member path runs along Z")
        points.append(z)
        endpoint = fields + 18
    curve = _curve_fields(history, heads[2])
    require(curve is not None and unpack_from("<HHIdi", history, curve) == (0, 1, 1, -1, 0)
            and points[0] == 0 and points[1] > 0 and b"moWeldSegSkIndex_c" in history[member.offset:],
            "The structural path is not a single origin-based line")
    return endpoint, points[1]


def tube_section(profile):
    shape = profile.get("sketch", {})
    require(shape.get("to_model") == {"rotation": [1, 0, 0, 0, 1, 0, 0, 0, 1],
                                      "origin": [0, 0, 0], "scale": 1},
            "The supported tube profile is on XY at the origin")
    segments = shape.get("segments", ())
    require(len(segments) == 16 and all(not s.get("construction") for s in segments),
            "Expected sixteen tube curves")
    dims = {row["name"].partition("@")[0]: row for row in profile.get("dimensions", ())}
    square = set(dims) == {"D1", "Thickness", "V_leg"}
    require(square or set(dims) == {"D1", "Thickness", "V_leg", "H_leg"},
            "The structural member does not have the ISO tube dimensions")
    height = dims["V_leg"]["system_value"] * 1000
    width = height if square else dims["H_leg"]["system_value"] * 1000
    thickness = dims["Thickness"]["system_value"] * 1000
    radius = segments[8].get("radius", 0)
    section = valid_section(Tube(width, height, radius, thickness), square)
    arcs, lines = section.curves()

    def close_point(coords, xy):
        return all(abs(a - b) <= 1e-7 for a, b in zip(coords, (*xy, 0), strict=True))

    for s, (a, b) in zip(segments[:8], lines, strict=True):
        require(s["kind"] == "line" and close_point(s["start"], a) and close_point(s["end"], b),
                "The embedded tube outline differs from its dimensions")
    for s, (centre, a, b, r) in zip(segments[8:], arcs, strict=True):
        require(s["kind"] == "arc" and s["direction"] == 1 and not s["full_circle"]
                and abs(s["radius"] - r) <= 1e-7 and close_point(s["center"], centre)
                and close_point(s["start"], a) and close_point(s["end"], b),
                "The embedded tube corners differ from their dimensions")
    return section, square


def decode(path, tree):
    features = tree["features"]
    profiles = [row for row in features if row["type"] == "ProfileFeature"]
    if tuple(row["name"] for row in profiles) != ("3DSketch1", "Sketch1"):
        return None
    source = Path(path)
    if source.stat().st_size > 4 * 1024 * 1024:
        return None
    family, streams = read_streams(source.read_bytes())
    if family != "modern" or HISTORY not in streams or b"moWeldMemberFeat_c" not in streams[HISTORY]:
        return None
    raw = read_history(streams, [])
    recognized = {row["source_id"]: row["kind"] for row in raw if row["kind"] not in METADATA_TYPES}
    require(recognized == FEATURES and all(not row["suppressed"] for row in raw if row["source_id"] in FEATURES)
            and all(row["type"] in ("ProfileFeature", "RefPlane") for row in features),
            "Expected the measured simple weldment feature graph")
    history = streams[HISTORY]
    names = read_names(history)
    members = [row for row in names if row.object_id == 31]
    require(len(members) == 1 and any(row["source_id"] == 31 and row["name"] == members[0].value for row in raw),
            "Could not establish the structural member identity")
    section, square = tube_section(profiles[-1])
    _, length = rail_endpoint(history, names, members[0])
    return length * 1000, section, square, members[0].value


def remember(doc, path):
    doc.Meta = {**doc.Meta, MARKER: sha256(Path(path).read_bytes()).hexdigest()}


def same_member(a, b, faces=18, *, volume_tolerance=1e-9):
    return (all(shape.isValid() and len(shape.Solids) == 1 and len(shape.Faces) == faces for shape in (a, b))
            and isclose(a.Volume, b.Volume, rel_tol=volume_tolerance, abs_tol=1e-6)
            and isclose(a.common(b).Volume, b.Volume, rel_tol=volume_tolerance, abs_tol=1e-6))


def rebuild(doc, path, tree, bodies):
    if len(bodies) != 1:
        return False
    added = []
    try:
        model = decode(path, tree)
        if model is None:
            return False
        depth, section, square, label = model
        source = bodies[0][1]
        require(source.isValid() and len(source.Solids) == 1 and len(source.Faces) == 18,
                "Expected one exact source tube")
        rail = doc.addObject("Part::Line", "MemberPath")
        added.append(rail.Name)
        rail.Label = "3DSketch1"
        rail.X2 = 0
        rail.Z2 = depth
        profile = doc.addObject("Sketcher::SketchObject", "MemberProfile")
        added.append(profile.Name)
        profile.Label = "Sketch1"
        add_geometry(profile, section, square)
        member = doc.addObject("Part::Extrusion", "StructuralMember")
        added.append(member.Name)
        member.Label = label
        member.Base = profile
        member.DirMode = "Edge"
        member.DirLink = (rail, ["Edge1"])
        member.setExpression("LengthFwd", f"{rail.Name}.Z2")
        member.Solid = True
        doc.recompute()
        validate_sketch(profile, section, square)
        result = member.Shape
        require(same_member(result, source),
                "The rebuilt structural member diverges from its native body")
        rail.Visibility = False
        profile.Visibility = False
        member.Visibility = True
        return True
    except (ValueError, RuntimeError, KeyError, TypeError, AttributeError, OSError, StructError):
        for name in reversed(added):
            doc.removeObject(name)
        return False
