# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rebuild the three measured corner-treated loops on one native weldment sketch."""

from dataclasses import dataclass
from pathlib import Path
import re
from struct import error as StructError, pack, unpack_from

from .native_supporting_formats.iso_pipe_profile import require
from .native_supporting_formats.iso_tube_geometry import Tube, add_geometry, validate_sketch
from .native_weldment_frame import (
    GROUP_HEADER, HISTORY, METADATA, PATH_CONSTRAINTS, StructuralFrame, corner_options, curve_run, rectangle, rounded,
    same_frame, section_from_sketch,
)
from .sldtree.archive import read_names
from .sldtree.container import read_streams
from .sldtree.keywords import read_history
from .sldtree.legacy_markers import _identity, _record_lists
from .sldtree.selected_contour_records import declaration


MODELS = ((30, 28, 1), (36, 34, 8), (42, 40, 15))
FEATURE_KINDS = {25: "Weldment", 26: "Sketch", 30: "Structural Member", 28: "Sketch",
                 36: "Structural Member", 34: "Sketch", 42: "Structural Member", 40: "Sketch"}
CORNER_HEADER = pack("<II", 3, 3)


@dataclass(frozen=True)
class Group:
    label: str
    profile_label: str
    section: Tube
    path_curves: tuple
    corner: int
    gap: float
    cope: bool


def group_records(history, start, stop, first_id, section, separator=None):
    candidates = []
    size = f"{section.width:g} x {section.height:g} x {section.thickness:g}".encode("utf-16-le")
    suffix = b"\xff\xfe\xff\x00\xff\xfe\xff" + bytes((len(size) // 2,)) + size
    header = GROUP_HEADER if separator is None else separator
    for token in re.finditer(re.escape(CORNER_HEADER), history[start:stop]):
        corner = start + token.start()
        group = corner + 58
        if history[group:group + len(header)] != header:
            continue
        at = group + len(header)
        end = at + 3 * 18 + 12
        if end + len(suffix) > stop or history[end:end + len(suffix)] != suffix:
            continue
        links = tuple(unpack_from("<III", history, at + index * 18) for index in range(4))
        if links != tuple((26, first_id + index, 0) for index in range(4)):
            continue
        repeated = [history[at + index * 18 + 12:at + (index + 1) * 18] for index in range(3)]
        if len(set(repeated)) != 1 or (separator is not None and any(row != separator for row in repeated)):
            continue
        record_type, count, index_type = unpack_from("<HHH", repeated[0])
        if count != 1 or not (record_type & 0x8000 and index_type & 0x8000):
            continue
        candidates.append((*corner_options(history, corner), repeated[0]))
    require(len(candidates) == 1, "The native corner group references are unresolved")
    return candidates[0]


def validate_rectangle(curves):
    require(all(curve["kind"] == "line" for curve in curves), "Expected a four-line native weldment loop")
    x, y, z = curves[0]["start"]
    width = curves[0]["end"][0] - x
    height = curves[1]["end"][1] - y
    require(z == 0 and width > 0 and height > 0, "Expected a positive planar weldment loop")
    expected = [(rounded((x + ax, y + ay, 0)), rounded((x + bx, y + by, 0)))
                for (ax, ay), (bx, by) in rectangle(width, height)]
    require([(rounded(s["start"]), rounded(s["end"])) for s in curves] == expected,
            "The native corner sketch branches or changes direction")


def coped_connection(history, offset, label, ident):
    at = offset + len(label.encode("utf-16-le")) + 5
    require(history[at:at + 5] == bytes(5)
            and history[at + 6:at + 20] == b"\0\0\xc0" + pack("<I", ident) + bytes(4) + b"\xff\xfe\xff"
            and history[at + 5] in (0, 4), "Unexpected native structural-member connection field")
    return history[at + 5] == 4


def decode(path, tree):
    profiles = [item for item in tree["features"] if item["type"] == "ProfileFeature"]
    if len(profiles) != 4 or profiles[0].get("sketch", {}).get("to_model") != _identity():
        return None
    source = Path(path)
    if source.stat().st_size > 4 * 1024 * 1024:
        return None
    family, streams = read_streams(source.read_bytes())
    if family != "modern" or HISTORY not in streams:
        return None
    history = streams[HISTORY]
    raw = [row for row in read_history(streams, []) if row["kind"] not in METADATA]
    require(len(raw) == len(FEATURE_KINDS) and {row["source_id"]: row["kind"] for row in raw} == FEATURE_KINDS
            and all(not row["suppressed"] for row in raw), "Expected the measured three native corner-treated groups")
    labels = {row["source_id"]: row["name"] for row in raw}
    require([item["name"] for item in profiles] == [labels[x] for x in (26, 28, 34, 40)]
            and not profiles[0]["dimensions"], "The native sketch roster does not match the measured frame set")
    names = read_names(history)
    owners = {}
    for ident, name in labels.items():
        matches = [record.offset for record in names if record.object_id == ident and record.value == name]
        require(len(matches) == 1, "A native member or sketch has an ambiguous identity")
        owners[ident] = matches[0]
    ordered = (25, 26, 30, 28, 36, 34, 42, 40)
    require([owners[x] for x in ordered] == sorted(owners.values()), "Unexpected structural group order")
    for ident, kind in ((25, "moWeldmentFeature_c"), (26, "moProfileFeature_c"), (30, "moWeldMemberFeat_c")):
        marker = declaration(kind)
        require(history[owners[ident] - len(marker):owners[ident]] == marker, "Missing native weldment declaration")
    runs = _record_lists(history)
    path_curves = curve_run(history, runs, owners[26], owners[30], 13, 12)
    require(rounded(path_curves[0]["start"]) == (0., 0., 0.), "The first frame is not attached to the sketch origin")
    groups = []
    separator = None
    for index, (member, profile, first_id) in enumerate(MODELS):
        stop = owners[MODELS[index + 1][0]] if index + 1 < len(MODELS) else len(history)
        curves = tuple(path_curves[index * 4:index * 4 + 4])
        validate_rectangle(curves)
        section = section_from_sketch(profiles[index + 1], curve_run(history, runs, owners[profile], stop, 34, 16))
        corner, gap, separator = group_records(history, owners[profile], stop, first_id, section, separator)
        cope = coped_connection(history, owners[member], labels[member], member)
        require(corner == index + 1 and (not cope or (corner == 3 and gap == 0)), "Unexpected native corner sequence")
        groups.append(Group(labels[member], labels[profile], section, curves, corner, gap, cope))
    return labels[25], labels[26], groups


def add_path(doc, label, groups):
    import FreeCAD as App
    import Part
    import Sketcher

    path = doc.addObject("Sketcher::SketchObject", "WeldmentPaths")
    path.Label = label
    path.addGeometry([Part.LineSegment(App.Vector(*curve["start"]), App.Vector(*curve["end"]))
                      for group in groups for curve in group.path_curves], False)
    constraints = [Sketcher.Constraint(*PATH_CONSTRAINTS[0])]
    for i in range(len(groups)):
        offset = i * 4
        for kind, first, *params in PATH_CONSTRAINTS[1:]:
            if kind == "Coincident":
                first_pos, second, second_pos = params
                constraints.append(Sketcher.Constraint(kind, first + offset, first_pos, second + offset, second_pos))
            else:
                constraints.append(Sketcher.Constraint(kind, first + offset))
    path.addConstraint(constraints)
    doc.recompute()
    require(path.solve() == 0, "The weldment path sketch did not solve")
    return path


def resolved_edges(path, curves):
    def signature(endpoints):
        return tuple(sorted(rounded(endpoint) for endpoint in endpoints))

    edges = [(i, signature(tuple(vertex.Point) for vertex in edge.Vertexes))
             for i, edge in enumerate(path.Shape.Edges, 1)]
    numbers = []
    for curve in curves:
        wanted = signature((curve["start"], curve["end"]))
        matches = [number for number, actual in edges if actual == wanted]
        require(len(matches) == 1, "The native weldment path edge could not be linked")
        numbers.append(matches[0])
    return numbers


def rebuild(doc, path, tree, bodies):
    if len(bodies) != 12:
        return False
    before = {obj.Name for obj in doc.Objects}
    try:
        model = decode(path, tree)
        if model is None:
            return False
        weldment_label, path_label, groups = model
        sketch = add_path(doc, path_label, groups)
        weldment = doc.addObject("App::DocumentObjectGroup", "NativeCornerWeldment")
        weldment.Label = weldment_label
        members = []
        for group in groups:
            profile = doc.addObject("Sketcher::SketchObject", "CornerTubeProfile")
            profile.Label = group.profile_label
            add_geometry(profile, group.section, True)
            member = doc.addObject("Part::FeaturePython", "CornerStructuralMember")
            member.Label = group.label
            StructuralFrame(member, sketch, profile, resolved_edges(sketch, group.path_curves),
                            group.corner, group.gap, cope=group.cope)
            weldment.addObject(member)
            members.append(member)
        doc.recompute()
        for group, member in zip(groups, members, strict=True):
            validate_sketch(member.Profile, group.section, True)
        require(all(len(member.Shape.Solids) == 4 for member in members)
                and same_frame([solid for member in members for solid in member.Shape.Solids], bodies),
                "The reconstructed corner groups differ from the native bodies")
        sketch.Visibility = False
        for member in members:
            member.Profile.Visibility = False
        return True
    except (AttributeError, KeyError, OSError, RuntimeError, StructError, TypeError, ValueError):
        for obj in reversed(doc.Objects):
            if obj.Name not in before:
                doc.removeObject(obj.Name)
        return False
