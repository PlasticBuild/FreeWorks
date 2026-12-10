# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rebuild the native four-line weldment group with an embedded square tube section."""

from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from struct import error as StructError, unpack_from

from .native_straight_weldment import HISTORY, METADATA_TYPES, same_member
from .native_supporting_formats.iso_pipe_profile import require
from .native_supporting_formats.iso_tube_geometry import Tube, add_geometry, validate_sketch
from .native_supporting_formats.iso_tube_profile import valid_section
from .native_weldment_geometry import CORNERS, structural_bodies
from .sldtree.archive import read_names
from .sldtree.container import read_streams
from .sldtree.keywords import read_history
from .sldtree.legacy_markers import _emit_curve, _identity, _point_coordinates, _record_lists
from .sldtree.selected_contour_records import declaration


FEATURE_KINDS = {25: "Weldment", 26: "Sketch", 30: "Sketch", 32: "Structural Member"}
METADATA = METADATA_TYPES | {"Text", "Lights, Cameras and Scene"}
MARKER = "FreeWorksNativeWeldmentFrameSha256"
GROUP_HEADER = declaration("moWeldSegSkIndices_c") + b"\x01\x00" + declaration("moWeldSegSkIndex_c")
PATH_CONSTRAINTS = (
    ("Coincident", 0, 1, -1, 1), ("Coincident", 0, 1, 1, 1), ("Coincident", 0, 2, 3, 1),
    ("Coincident", 1, 2, 2, 1), ("Coincident", 2, 2, 3, 2),
    ("Horizontal", 0), ("Vertical", 1), ("Horizontal", 2), ("Vertical", 3),
)


@dataclass(frozen=True)
class Frame:
    width: float
    height: float
    section: Tube
    weldment: str
    path: str
    profile: str
    member: str
    paths: tuple[int, ...]
    corner: int
    gap: float


def curve_run(history, runs, start, stop, point_count, curve_count):
    candidates = [run for run in runs if start < run.first < stop]
    require(len(candidates) == 1, "Expected one native sketch roster")
    roster = candidates[0]
    require(len(roster.points) == point_count and len(roster.curves) == curve_count
            and roster.curves[-1] < stop, "The native sketch roster has unexpected entries")
    points = [_point_coordinates(history, at) for at in roster.points]
    result = []
    for at in roster.curves:
        curve, error = _emit_curve(history, at, points)
        require(curve is not None and error is None and not curve["construction"],
                "The native weldment sketch contains an unresolved curve")
        result.append(curve)
    return result


def rectangle(width, height):
    start, right, top, corner = (0., 0.), (width, 0.), (0., height), (width, height)
    return (start, right), (start, top), (top, corner), (right, corner)


def rounded(coordinates):
    return tuple(round(value, 7) for value in coordinates)


def signature_lines(lines):
    return Counter(tuple(sorted((rounded(a), rounded(b)))) for a, b in lines)


def section_from_sketch(profile, curves):
    dims = {item["name"].partition("@")[0]: item for item in profile["dimensions"]}
    require(set(dims) == {"V_leg", "Thickness", "D1"} and all(s["kind"] in ("line", "arc") for s in curves),
            "Expected the native rounded square tube dimensions")
    width = dims["V_leg"]["system_value"] * 1000
    wall = dims["Thickness"]["system_value"] * 1000
    arcs = [s for s in curves if s["kind"] == "arc"]
    require(len(arcs) == 8 and all(s["direction"] == 1 and not s["full_circle"] for s in arcs),
            "Expected eight bounded native tube corners")
    section = valid_section(Tube(width, width, max(s["radius"] for s in arcs), wall), True)
    expected_arcs, expected_lines = section.curves()
    actual_arcs = Counter((rounded(s["center"][:2]), rounded(s["start"][:2]), rounded(s["end"][:2]),
                           round(s["radius"], 7)) for s in arcs)
    require(actual_arcs == Counter((rounded(c), rounded(a), rounded(b), round(r, 7))
                                   for c, a, b, r in expected_arcs)
            and signature_lines((s["start"][:2], s["end"][:2]) for s in curves if s["kind"] == "line")
            == signature_lines(expected_lines), "The embedded square tube section has unexpected geometry")
    return section


def segment_links(history, profile, section):
    at = history.find(GROUP_HEADER, profile.offset)
    require(at >= 0 and history.find(GROUP_HEADER, at + len(GROUP_HEADER)) < 0,
            "Expected one native four-segment group")
    code, gap = corner_options(history, at - 58)
    require(code in (0, 1), "Expected a straight or mitered frame group")
    start = at + len(GROUP_HEADER)
    links = tuple(unpack_from("<III", history, start + index * 18) for index in range(4))
    require(links == tuple((26, index, 0) for index in range(1, 5)),
            "The structural group does not link to the four frame sketch segments")
    end = start + 3 * 18 + 12
    size_name = f"{section.width:g} x {section.height:g} x {section.thickness:g}".encode("utf-16-le")
    require(history[end:end + 8] == b"\xff\xfe\xff\x00\xff\xfe\xff" + bytes((len(size_name) // 2,))
            and history[end + 8:end + 8 + len(size_name)] == size_name,
            "The linked profile size differs from the embedded square tube")
    return tuple(index for _, index, _ in links), code, gap


def corner_options(history, offset):
    from math import isfinite

    require(offset >= 0, "Missing native weldment corner descriptor")
    a, b, gap, other_groups, code, options = unpack_from("<IIddII", history, offset)
    require((a, b, other_groups, options) == (3, 3, 0., 0) and 0 <= code < len(CORNERS)
            and isfinite(gap) and gap >= 0 and (code != 0 or gap == 0),
            "Unexpected structural member corner options")
    return code, gap * 1000


def decode(path, tree):
    profiles = [item for item in tree["features"] if item["type"] == "ProfileFeature"]
    if len(profiles) != 2 or profiles[0].get("sketch", {}).get("to_model") != _identity():
        return None
    source = Path(path)
    if source.stat().st_size > 4 * 1024 * 1024:
        return None
    family, streams = read_streams(source.read_bytes())
    if family != "modern" or HISTORY not in streams or b"moWeldMemberFeat_c" not in streams[HISTORY]:
        return None
    history = streams[HISTORY]
    raw = [row for row in read_history(streams, []) if row["kind"] not in METADATA]
    require(len(raw) == len(FEATURE_KINDS) and {row["source_id"]: row["kind"] for row in raw} == FEATURE_KINDS
            and all(not row["suppressed"] for row in raw), "Expected the measured native weldment feature roster")
    labeled = {row["source_id"]: row["name"] for row in raw}
    require([item["name"] for item in profiles] == [labeled[26], labeled[30]],
            "Could not establish the identities of the path and profile sketches")
    owners = {}
    names = read_names(history)
    for ident, kind in ((25, "moWeldmentFeature_c"), (26, "moProfileFeature_c"), (32, "moWeldMemberFeat_c")):
        marker = declaration(kind)
        matches = [row for row in names if row.object_id == ident and row.value == labeled[ident]
                   and history[row.offset - len(marker):row.offset] == marker]
        require(len(matches) == 1, "The weldment feature declaration is missing or ambiguous")
        owners[ident] = matches[0]
    sections = [row for row in names if row.object_id == 30 and row.value == labeled[30]]
    require(len(sections) == 1, "The native member has no unique embedded section sketch")
    owners[30] = sections[0]
    require(owners[25].offset < owners[26].offset < owners[32].offset < owners[30].offset,
            "The native weldment feature order changed")

    runs = _record_lists(history)
    path_curves = curve_run(history, runs, owners[26].offset, owners[32].offset, 5, 4)
    dims = {item["name"].partition("@")[0]: item["system_value"] * 1000 for item in profiles[0]["dimensions"]}
    require(set(dims) == {"D1", "D2"} and dims["D1"] > 0 and dims["D2"] > 0,
            "Expected two driving frame dimensions")
    width, height = dims["D1"], dims["D2"]
    require(all(s["kind"] == "line" for s in path_curves) and
            [(rounded(s["start"]), rounded(s["end"])) for s in path_curves] ==
            [(rounded((*a, 0)), rounded((*b, 0))) for a, b in rectangle(width, height)],
            "The native path is not an origin-aligned frame with the measured segment order")
    section_curves = curve_run(history, runs, owners[30].offset, len(history), 34, 16)
    section = section_from_sketch(profiles[1], section_curves)
    paths, corner, gap = segment_links(history, owners[30], section)
    return Frame(width, height, section, labeled[25], labeled[26], labeled[30], labeled[32], paths, corner, gap)


def add_frame_path(doc, frame):
    import FreeCAD as App
    import Part
    import Sketcher

    path = doc.addObject("Sketcher::SketchObject", "FramePath")
    path.Label = frame.path
    path.addGeometry([Part.LineSegment(App.Vector(*a, 0), App.Vector(*b, 0))
                      for a, b in rectangle(frame.width, frame.height)], False)
    specifications = (*PATH_CONSTRAINTS, ("Distance", 0, frame.width), ("Distance", 1, frame.height))
    path.addConstraint([Sketcher.Constraint(*specification) for specification in specifications])
    path.renameConstraint(9, "D1")
    path.renameConstraint(10, "D2")
    return path


class StructuralFrame:
    """One structural member feature with four linked, independently swept segments."""

    def __init__(self, obj, path, profile, segments, corner=0, gap=0., cope=False):
        obj.addProperty("App::PropertyLinkSub", "Path", "Weldment", "The structural member's path segments")
        obj.addProperty("App::PropertyLink", "Profile", "Weldment", "The native tube section")
        obj.addProperty("App::PropertyEnumeration", "CornerTreatment", "Weldment", "The structural group corner treatment")
        obj.addProperty("App::PropertyLength", "GapWithinGroup", "Weldment", "Clearance at a corner within the group")
        obj.addProperty("App::PropertyBool", "CopedCut", "Weldment", "Shape the butting end to the exterior of its adjacent member")
        obj.Path = (path, [f"Edge{index}" for index in segments])
        obj.Profile = profile
        obj.CornerTreatment = list(CORNERS)
        obj.CornerTreatment = CORNERS[corner]
        obj.GapWithinGroup = gap
        obj.CopedCut = cope
        obj.Proxy = self

    def execute(self, obj):
        import Part

        path, links = obj.Path
        bodies = structural_bodies(path, links, obj.Profile, getattr(obj, "CornerTreatment", "None"),
                                   float(getattr(obj, "GapWithinGroup", 0)), getattr(obj, "CopedCut", False))
        obj.Shape = Part.makeCompound(bodies)

    def dumps(self):
        return None

    def loads(self, state):
        pass


def remember(doc, path):
    doc.Meta = {**doc.Meta, MARKER: sha256(Path(path).read_bytes()).hexdigest()}


def same_frame(solids, native_bodies):
    if not solids or len(solids) != len(native_bodies):
        return False
    remaining = list(solids)
    for _, source_shape, _ in native_bodies:
        faces = len(source_shape.Faces)
        tolerance = 2e-8 if faces == 21 else 1e-9
        match = next((shape for shape in remaining if same_member(shape, source_shape, faces, volume_tolerance=tolerance)
                      and (faces != 21 or shape.cut(source_shape).Volume + source_shape.cut(shape).Volume <= 1e-6)), None)
        if match is None:
            return False
        remaining.remove(match)
    return True


def rebuild(doc, path, tree, bodies):
    if len(bodies) != 4:
        return False
    before = {obj.Name for obj in doc.Objects}
    try:
        frame = decode(path, tree)
        if frame is None:
            return False
        path = add_frame_path(doc, frame)
        profile = doc.addObject("Sketcher::SketchObject", "FrameTubeProfile")
        profile.Label = frame.profile
        add_geometry(profile, frame.section, True)
        weldment = doc.addObject("App::DocumentObjectGroup", "NativeWeldment")
        weldment.Label = frame.weldment
        member = doc.addObject("Part::FeaturePython", "StructuralFrame")
        member.Label = frame.member
        StructuralFrame(member, path, profile, frame.paths, frame.corner, frame.gap)
        weldment.addObject(member)
        doc.recompute()
        validate_sketch(profile, frame.section, True)
        require(path.FullyConstrained and same_frame(member.Shape.Solids, bodies),
                "A rebuilt frame body differs from its native shape")
        profile.Visibility = False
        path.Visibility = False
        return True
    except (AttributeError, KeyError, OSError, RuntimeError, StructError, TypeError, ValueError):
        for obj in reversed(doc.Objects):
            if obj.Name not in before:
                doc.removeObject(obj.Name)
        return False
